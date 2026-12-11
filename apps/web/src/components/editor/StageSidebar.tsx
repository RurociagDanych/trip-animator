import { Link } from "@tanstack/react-router";
import {
  ChevronLeft,
  Focus,
  Layers,
  Loader2,
  RotateCcw,
  Sparkles,
  Upload,
  X,
  Zap,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { ApiError } from "../../lib/api/client";
import { stagesApi } from "../../lib/api/endpoints";
import type {
  PalettePreset,
  ProjectPhotoOut,
  RenderSpecV2,
  SettlementLabelMode,
  StageCameraOverride,
  StageOut,
  StageSplitRequest,
  TransitionIcon,
} from "../../lib/api/types";
import {
  type MatchedPhoto,
} from "../../lib/geo/photos";
import {
  type SidebarTab,
} from "../../lib/state/editor-store";
import { PhotoDisplaySettings } from "./PhotoDisplaySettings";
import { PhotoStopsSection } from "./PhotoStopsSection";
import {
  type ActivityType,
} from "../icons";
import { StageEditorForm } from "./stage-sidebar/StageEditorForm";
import { StageDayGroup } from "./stage-sidebar/StageDayGroup";
import { StageWarningsSummary } from "./stage-sidebar/StageWarningsSummary";
import { UploadStatus, type UploadQueueItem } from "./stage-sidebar/UploadStatus";

export interface StageSidebarProps {
  projectId: string;
  stages: readonly StageOut[];
  spec: RenderSpecV2;
  selectedStageId: string | null;
  stravaConnected: boolean;
  photos?: readonly ProjectPhotoOut[];
  matchedPhotos?: readonly MatchedPhoto[];
  googlePhotosConfigured?: boolean;
  activeTab?: SidebarTab;
  pinModePhotoId?: string | null;
  onTabChange?: (tab: SidebarTab) => void;
  onTogglePinMode?: (photoId: string | null) => void;
  onSelectStage: (stageId: string | null) => void;
  onStagesMutated: () => Promise<void> | void;
  onPhotosMutated?: () => Promise<void> | void;
  onStageColorChange: (stageId: string, colorHex: string) => void;
  onStageTransitionChange: (stageId: string, transition: TransitionIcon) => void;
  onStageCameraOverrideChange?: (stageId: string, override: StageCameraOverride | null) => void;
  suggestedUniformStageZoom?: number;
  onApplyUniformStageZoom?: () => void;
  onResetStageCameraOverrides?: () => void;
  onStageSettlementLabelModeChange?: (stageId: string, mode: SettlementLabelMode | null) => void;
  onUpdateSpec?: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
  onOpenStravaModal: () => void;
}


export function StageSidebar({
  projectId,
  stages,
  spec,
  selectedStageId,
  stravaConnected,
  photos = [],
  matchedPhotos = [],
  googlePhotosConfigured = false,
  activeTab: controlledTab,
  pinModePhotoId = null,
  onTabChange,
  onTogglePinMode,
  onSelectStage,
  onStagesMutated,
  onPhotosMutated,
  onStageColorChange,
  onStageTransitionChange,
  onStageCameraOverrideChange,
  suggestedUniformStageZoom,
  onApplyUniformStageZoom,
  onResetStageCameraOverrides,
  onStageSettlementLabelModeChange,
  onUpdateSpec,
  onOpenStravaModal,
}: StageSidebarProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [internalTab, setInternalTab] = useState<SidebarTab>("stages");
  const activeTab = controlledTab ?? internalTab;
  const setActiveTab = (tab: SidebarTab) => {
    setInternalTab(tab);
    onTabChange?.(tab);
  };
  const [isDragOver, setIsDragOver] = useState(false);
  const [uploads, setUploads] = useState<UploadQueueItem[]>([]);
  const [dragStageId, setDragStageId] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [uploadsExpanded, setUploadsExpanded] = useState(false);
  const [warningsExpanded, setWarningsExpanded] = useState(false);
  const [collapsedDays, setCollapsedDays] = useState<Record<number, boolean>>({});
  const [palettePreset, setPalettePreset] = useState<PalettePreset>("alpine-dawn");
  const [confirmDeleteStageId, setConfirmDeleteStageId] = useState<string | null>(null);

  const selectedStage = useMemo(
    () => stages.find((s) => s.id === selectedStageId) ?? null,
    [stages, selectedStageId],
  );

  const orderedStages = useMemo(
    () =>
      [...stages].sort(
        (a, b) => a.day_index - b.day_index || a.stage_order - b.stage_order,
      ),
    [stages],
  );

  const groupedByDay = useMemo(() => {
    const groups = new Map<number, StageOut[]>();
    for (const s of orderedStages) {
      const existing = groups.get(s.day_index);
      if (existing) {
        existing.push(s);
      } else {
        groups.set(s.day_index, [s]);
      }
    }
    return Array.from(groups.entries()).sort((a, b) => a[0] - b[0]);
  }, [orderedStages]);

  const visualStages = useMemo(
    () => groupedByDay.flatMap(([, dayStages]) => dayStages),
    [groupedByDay],
  );

  const visualIndexById = useMemo(() => {
    const map = new Map<string, number>();
    visualStages.forEach((s, idx) => map.set(s.id, idx));
    return map;
  }, [visualStages]);

  const aggregatedWarnings = useMemo(() => {
    const byMessage = new Map<
      string,
      { code: string; message: string; stageNames: string[] }
    >();
    for (const stage of visualStages) {
      for (const w of stage.warnings) {
        const key = `${w.code}::${w.message}`;
        const existing = byMessage.get(key);
        if (existing) {
          if (!existing.stageNames.includes(stage.name)) {
            existing.stageNames.push(stage.name);
          }
        } else {
          byMessage.set(key, {
            code: w.code,
            message: w.message,
            stageNames: [stage.name],
          });
        }
      }
    }
    return Array.from(byMessage.values());
  }, [visualStages]);

  async function handleTrackFiles(fileList: FileList | File[]) {
    const files = Array.from(fileList).filter((f) => {
      const lower = f.name.toLowerCase();
      return (
        lower.endsWith(".gpx") ||
        lower.endsWith(".fit") ||
        lower.endsWith(".tcx") ||
        f.type.includes("gpx") ||
        f.type.includes("xml")
      );
    });
    if (files.length === 0) {
      setActionError("Select one or more .gpx, .fit, or .tcx files to upload.");
      return;
    }
    setActionError(null);

    const maxDay = orderedStages.reduce((acc, s) => Math.max(acc, s.day_index), 0);
    let nextDay = maxDay === 0 ? 1 : maxDay;

    const initialQueue: UploadQueueItem[] = files.map((file, i) => ({
      key: `${Date.now()}-${i}-${file.name}`,
      filename: file.name,
      status: "uploading",
    }));
    setUploads(initialQueue);

    for (let i = 0; i < files.length; i++) {
      const file = files[i]!;
      const itemKey = initialQueue[i]!.key;
      const lower = file.name.toLowerCase();
      try {
        const created =
          lower.endsWith(".fit") || lower.endsWith(".tcx")
            ? await stagesApi.uploadTrack(projectId, file, { dayIndex: nextDay })
            : await stagesApi.uploadGpx(projectId, file, { dayIndex: nextDay });
        nextDay += 1;
        setUploads((prev) =>
          prev.map((u) => (u.key === itemKey ? { ...u, status: "succeeded" } : u)),
        );
        onSelectStage(created.id);
      } catch (err) {
        const msg = err instanceof ApiError ? err.message : "Track upload failed";
        setUploads((prev) =>
          prev.map((u) => (u.key === itemKey ? { ...u, status: "failed", error: msg } : u)),
        );
      }
    }

    await onStagesMutated();
  }

  async function handleAutoOrganize() {
    setBusyAction("auto-organize");
    setActionError(null);
    try {
      const resolvedTimeZone =
        typeof Intl !== "undefined"
          ? Intl.DateTimeFormat().resolvedOptions().timeZone || undefined
          : undefined;
      await stagesApi.autoOrganize(projectId, {
        palette_preset: palettePreset,
        assign_overnight_icons: true,
        ...(resolvedTimeZone ? { timezone: resolvedTimeZone } : {}),
      });
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to auto-organize trip");
    } finally {
      setBusyAction(null);
    }
  }

  async function moveStage(stageId: string, direction: -1 | 1) {
    const idx = visualStages.findIndex((s) => s.id === stageId);
    const targetIdx = idx + direction;
    if (idx < 0 || targetIdx < 0 || targetIdx >= visualStages.length) {
      return;
    }
    const moved = visualStages[idx]!;
    const target = visualStages[targetIdx]!;
    const nextOrder = [...visualStages];
    nextOrder[idx] = target;
    nextOrder[targetIdx] = moved;

    const dayIndices =
      moved.day_index !== target.day_index
        ? { [moved.id]: target.day_index, [target.id]: moved.day_index }
        : undefined;

    setBusyAction(`reorder-${stageId}`);
    setActionError(null);
    try {
      await stagesApi.reorder(projectId, {
        stage_ids: nextOrder.map((s) => s.id),
        ...(dayIndices ? { day_indices: dayIndices } : {}),
      });
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to reorder stages");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDropReorder(targetStageId: string) {
    if (!dragStageId || dragStageId === targetStageId) {
      setDragStageId(null);
      return;
    }
    const fromIdx = visualStages.findIndex((s) => s.id === dragStageId);
    const toIdx = visualStages.findIndex((s) => s.id === targetStageId);
    setDragStageId(null);
    if (fromIdx < 0 || toIdx < 0) {
      return;
    }
    const moved = visualStages[fromIdx]!;
    const target = visualStages[toIdx]!;
    const reordered = [...visualStages];
    const [removed] = reordered.splice(fromIdx, 1);
    reordered.splice(toIdx, 0, removed!);

    const targetDay = target.day_index;
    const dayIndices =
      moved.day_index !== targetDay ? { [moved.id]: targetDay } : undefined;
    const nextOrder = reordered
      .map((s, pos) => ({
        stage: s,
        pos,
        effectiveDay: s.id === moved.id ? targetDay : s.day_index,
      }))
      .sort((a, b) => a.effectiveDay - b.effectiveDay || a.pos - b.pos)
      .map((entry) => entry.stage);

    setBusyAction(`reorder-${targetStageId}`);
    setActionError(null);
    try {
      await stagesApi.reorder(projectId, {
        stage_ids: nextOrder.map((s) => s.id),
        ...(dayIndices ? { day_indices: dayIndices } : {}),
      });
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to reorder stages");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSaveStageDetails(
    stage: StageOut,
    draft: {
      name: string;
      day: string;
      trimStart: string;
      trimEnd: string;
      activityType: ActivityType;
    },
  ) {
    const trimmedName = draft.name.trim();
    if (!trimmedName) {
      setActionError("Stage name cannot be empty.");
      return;
    }
    const parsedDay = Number.parseInt(draft.day, 10);
    if (!Number.isFinite(parsedDay) || parsedDay < 1 || parsedDay > 365) {
      setActionError("Day index must be between 1 and 365.");
      return;
    }

    const trimStartVal = draft.trimStart.trim() === "" ? null : Number(draft.trimStart);
    const trimEndVal = draft.trimEnd.trim() === "" ? null : Number(draft.trimEnd);

    if (trimStartVal !== null && (!Number.isFinite(trimStartVal) || trimStartVal < 0)) {
      setActionError("Trim start must be >= 0 seconds.");
      return;
    }
    if (trimEndVal !== null && (!Number.isFinite(trimEndVal) || trimEndVal <= 0)) {
      setActionError("Trim end must be > 0 seconds.");
      return;
    }
    if (trimStartVal !== null && trimEndVal !== null && trimEndVal <= trimStartVal) {
      setActionError("Trim end must be greater than trim start.");
      return;
    }

    setBusyAction(`update-${stage.id}`);
    setActionError(null);
    try {
      await stagesApi.update(projectId, stage.id, {
        name: trimmedName,
        day_index: parsedDay,
        trim_start_s: trimStartVal,
        trim_end_s: trimEndVal,
        activity_type: draft.activityType,
      });
      if (parsedDay !== stage.day_index && visualStages.length > 1) {
        const currentByOrder = [...stages].sort((a, b) => a.stage_order - b.stage_order);
        const aligned = [...stages]
          .map((s) => (s.id === stage.id ? { ...s, day_index: parsedDay } : s))
          .sort((a, b) => a.day_index - b.day_index || a.stage_order - b.stage_order);
        const orderChanged = aligned.some((s, idx) => s.id !== currentByOrder[idx]?.id);
        if (orderChanged) {
          await stagesApi.reorder(projectId, {
            stage_ids: aligned.map((s) => s.id),
          });
        }
      }
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to update stage");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleClearTrim(stage: StageOut) {
    setBusyAction(`update-${stage.id}`);
    setActionError(null);
    try {
      await stagesApi.update(projectId, stage.id, {
        trim_start_s: null,
        trim_end_s: null,
      });
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to reset trim");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeleteStage(stageId: string) {
    setConfirmDeleteStageId(null);
    setBusyAction(`delete-${stageId}`);
    setActionError(null);
    try {
      await stagesApi.delete(projectId, stageId);
      await onStagesMutated();
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : "Failed to delete stage");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSplitStage(
    stage: StageOut,
    payload: StageSplitRequest,
  ): Promise<string | null> {
    setBusyAction(`split-${stage.id}`);
    setActionError(null);
    try {
      const res = await stagesApi.split(projectId, stage.id, payload);
      onSelectStage(res.part2.id);
      await onStagesMutated();
      onSelectStage(res.part2.id);
      return null;
    } catch (err) {
      return err instanceof ApiError ? err.message : "Failed to split stage";
    } finally {
      setBusyAction(null);
    }
  }

  return (
    <aside
      aria-label="Stages and telemetry sources"
      className="flex min-h-0 flex-col border-b border-border bg-surface lg:col-span-3 lg:border-r lg:border-b-0"
    >
      <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2 text-xs font-semibold text-ink">
          <Layers className="h-4 w-4 text-sky-accent" aria-hidden="true" />
          <span>Trip stages</span>
          <span className="tabular-telemetry rounded bg-elevated px-1.5 py-0.5 text-[10px] text-ink-muted">
            {stages.length}
          </span>
        </div>
        <Link
          to="/"
          className="inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink"
        >
          <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
          <span>All trips</span>
        </Link>
      </div>

      <div
        role="tablist"
        aria-label="Sidebar sections"
        className="grid grid-cols-2 border-b border-border bg-canvas/50 p-1"
      >
        {(
          [
            { id: "stages", label: `Stages (${stages.length})` },
            { id: "photos", label: `Photos (${photos.length})` },
          ] as const
        ).map((tab) => {
          const effectiveTab = activeTab === "photos" ? "photos" : "stages";
          const active = effectiveTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded py-1.5 text-xs font-medium transition-colors ${
                active ? "bg-elevated text-sky-accent" : "text-ink-muted hover:text-ink"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {activeTab !== "photos" ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <div
            data-testid="stages-list-pane"
            className={`min-h-0 flex-1 space-y-3 overflow-y-auto p-3 ${
              selectedStage ? "basis-1/2" : ""
            }`}
          >
            <div className="space-y-2">
              <div
                role="button"
                tabIndex={0}
                aria-label="Drop GPX files or click to browse"
                onClick={() => fileInputRef.current?.click()}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    fileInputRef.current?.click();
                  }
                }}
                onDragEnter={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setIsDragOver(true);
                }}
                onDragOver={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setIsDragOver(true);
                }}
                onDragLeave={() => setIsDragOver(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setIsDragOver(false);
                  if (e.dataTransfer.files.length > 0) {
                    void handleTrackFiles(Array.from(e.dataTransfer.files));
                  }
                }}
                className={`cursor-pointer rounded-md border border-dashed p-3 text-center transition-colors ${
                  isDragOver
                    ? "border-sky-accent bg-sky-accent/10"
                    : "border-border bg-canvas/60 hover:border-sky-accent/50"
                }`}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".gpx,.fit,.tcx,application/gpx+xml,application/octet-stream,application/vnd.garmin.tcx+xml"
                  multiple
                  className="hidden"
                  onClick={(e) => e.stopPropagation()}
                  onChange={(e) => {
                    if (e.currentTarget.files && e.currentTarget.files.length > 0) {
                      const selectedFiles = Array.from(e.currentTarget.files);
                      e.currentTarget.value = "";
                      void handleTrackFiles(selectedFiles);
                    }
                  }}
                />
                <Upload className="mx-auto h-4 w-4 text-sky-accent" aria-hidden="true" />
                <p className="mt-1 text-xs font-medium text-ink">
                  Drop GPX, FIT, or TCX tracks
                </p>
                <p className="mt-0.5 text-[11px] text-ink-muted">
                  Multi-file (.gpx, .fit, .tcx) • 25 MiB max
                </p>
              </div>

              <button
                type="button"
                onClick={onOpenStravaModal}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-border bg-elevated px-3 py-1.5 text-xs font-medium text-ink hover:border-amber-accent/60 hover:text-amber-accent transition-colors"
              >
                <Zap className="h-3.5 w-3.5 text-amber-accent" aria-hidden="true" />
                <span>{stravaConnected ? "Import from Strava" : "Import Strava (connect on Dashboard)"}</span>
              </button>

              {visualStages.length > 0 ? (
                <div className="flex items-center gap-1.5 pt-0.5">
                  <select
                    aria-label="Trip color palette preset"
                    value={palettePreset}
                    onChange={(e) => setPalettePreset(e.currentTarget.value as PalettePreset)}
                    className="min-w-0 flex-1 rounded-md border border-border bg-elevated px-2 py-1.5 text-[11px] text-ink focus:border-sky-accent focus:outline-none"
                  >
                    <option value="alpine-dawn">Alpine Dawn</option>
                    <option value="topo-emerald">Topo Emerald</option>
                    <option value="stage-by-stage">Stage-by-Stage</option>
                  </select>
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => void handleAutoOrganize()}
                    className="inline-flex shrink-0 items-center gap-1 rounded-md border border-teal-accent/50 bg-teal-accent/10 px-2.5 py-1.5 text-[11px] font-medium text-teal-accent hover:bg-teal-accent/20 disabled:opacity-50"
                  >
                    {busyAction === "auto-organize" ? (
                      <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                    ) : (
                      <Sparkles className="h-3 w-3" aria-hidden="true" />
                    )}
                    <span>Auto-Organize Trip</span>
                  </button>
                </div>
              ) : null}

              {visualStages.length > 0 && onApplyUniformStageZoom ? (
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    data-testid="stages-apply-uniform-zoom"
                    disabled={busyAction !== null}
                    onClick={onApplyUniformStageZoom}
                    title="Apply the same adaptive target zoom to every stage, then fine-tune individual stages below"
                    className="inline-flex min-w-0 flex-1 items-center justify-center gap-1.5 rounded-md border border-sky-accent/50 bg-sky-accent/10 px-2.5 py-1.5 text-[11px] font-medium text-sky-accent hover:bg-sky-accent/20 disabled:opacity-50 transition-colors"
                  >
                    <Focus className="h-3 w-3 shrink-0" aria-hidden="true" />
                    <span className="truncate">
                      {typeof suggestedUniformStageZoom === "number"
                        ? `Uniform zoom (${suggestedUniformStageZoom.toFixed(1)})`
                        : "Apply uniform zoom"}
                    </span>
                  </button>
                  {onResetStageCameraOverrides ? (
                    <button
                      type="button"
                      data-testid="stages-reset-stage-zoom"
                      disabled={
                        busyAction !== null ||
                        Object.keys(spec.stage_camera_overrides).length === 0
                      }
                      onClick={onResetStageCameraOverrides}
                      title="Reset all stages back to Auto camera zoom and pace"
                      className="inline-flex shrink-0 items-center gap-1 rounded-md border border-border bg-elevated px-2 py-1.5 text-[11px] font-medium text-ink-muted hover:text-ink disabled:opacity-40 transition-colors"
                    >
                      <RotateCcw className="h-3 w-3" aria-hidden="true" />
                      <span>Reset all</span>
                    </button>
                  ) : null}
                </div>
              ) : null}
            </div>

            {uploads.length > 0 ? (
              <UploadStatus
                uploads={uploads}
                expanded={uploadsExpanded}
                onToggleExpanded={() => setUploadsExpanded((v) => !v)}
                onDismiss={() => {
                  setUploads([]);
                  setUploadsExpanded(false);
                }}
              />
            ) : null}

            {actionError ? (
              <div
                role="alert"
                className="rounded-md border border-coral-accent/40 bg-coral-accent/10 px-2.5 py-2 text-[11px] text-ink"
              >
                {actionError}
              </div>
            ) : null}

            {visualStages.length === 0 ? (
              <div className="rounded-md border border-border bg-canvas/40 p-4 text-center text-xs text-ink-muted">
                No stages yet. Drop a GPX/FIT/TCX file or import a Strava activity to build your trip.
              </div>
            ) : (
              <div className="space-y-3" aria-label="Ordered trip stages">
                {groupedByDay.map(([dayNum, dayStages]) => (
                  <StageDayGroup
                    key={dayNum}
                    dayNum={dayNum}
                    dayStages={dayStages}
                    isCollapsed={Boolean(collapsedDays[dayNum])}
                    spec={spec}
                    selectedStageId={selectedStageId}
                    visualIndexById={visualIndexById}
                    visualStageCount={visualStages.length}
                    busyAction={busyAction}
                    confirmDeleteStageId={confirmDeleteStageId}
                    onToggleCollapsed={() =>
                      setCollapsedDays((prev) => ({ ...prev, [dayNum]: !prev[dayNum] }))
                    }
                    onSelectStage={onSelectStage}
                    setDragStageId={setDragStageId}
                    setConfirmDeleteStageId={setConfirmDeleteStageId}
                    handleDropReorder={handleDropReorder}
                    moveStage={moveStage}
                    handleDeleteStage={handleDeleteStage}
                  />
                ))}

                {aggregatedWarnings.length > 0 ? (
                  <StageWarningsSummary
                    warnings={aggregatedWarnings}
                    expanded={warningsExpanded}
                    onToggle={() => setWarningsExpanded((v) => !v)}
                  />
                ) : null}
              </div>
            )}
          </div>

          {selectedStage ? (
            <div
              data-testid="inline-stage-editor-pane"
              className="min-h-0 flex-1 basis-1/2 space-y-3 overflow-y-auto border-t border-border bg-canvas/35 p-3"
            >
              <div className="flex items-center justify-between gap-2 border-b border-border/70 pb-2">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-sky-accent">
                  Edit stage
                </div>
                <button
                  type="button"
                  onClick={() => onSelectStage(null)}
                  aria-label="Deselect stage"
                  title="Deselect stage"
                  className="rounded p-1 text-ink-muted hover:bg-elevated hover:text-ink"
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>
              <StageEditorForm
                key={`${selectedStage.id}-${selectedStage.name}-${selectedStage.day_index}-${selectedStage.activity_type ?? "cycling"}-${selectedStage.trim_start_s ?? "n"}-${selectedStage.trim_end_s ?? "n"}-${selectedStage.distance_m}`}
                stage={selectedStage}
                stages={stages}
                matchedPhotos={matchedPhotos}
                spec={spec}
                busyAction={busyAction}
                onSave={(draft) => void handleSaveStageDetails(selectedStage, draft)}
                onClearTrim={() => void handleClearTrim(selectedStage)}
                onDelete={() => void handleDeleteStage(selectedStage.id)}
                onSplitStage={(payload) => handleSplitStage(selectedStage, payload)}
                onStageColorChange={onStageColorChange}
                onStageTransitionChange={onStageTransitionChange}
                onStageCameraOverrideChange={onStageCameraOverrideChange}
                onStageSettlementLabelModeChange={onStageSettlementLabelModeChange}
              />
            </div>
          ) : null}
        </div>
      ) : (
        <div className="flex-1 space-y-3 overflow-y-auto p-3">
          {onUpdateSpec ? (
            <PhotoDisplaySettings spec={spec} onUpdateSpec={onUpdateSpec} />
          ) : null}
          <PhotoStopsSection
            projectId={projectId}
            photos={photos}
            matchedPhotos={matchedPhotos}
            googlePhotosConfigured={googlePhotosConfigured}
            pinModePhotoId={pinModePhotoId}
            onTogglePinMode={onTogglePinMode}
            onPhotosMutated={onPhotosMutated}
          />
        </div>
      )}
    </aside>
  );
}
