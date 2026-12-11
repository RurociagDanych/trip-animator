/** Inline form for editing, trimming, splitting and styling the selected stage. */
import { useState } from "react";
import {
  Focus,
  Loader2,
  Scissors,
  Trash2,
} from "lucide-react";
import type {
  RenderSpecV2,
  SettlementLabelMode,
  StageCameraOverride,
  StageFocusMode,
  StageOut,
  StageSplitRequest,
  TransitionIcon,
} from "../../../lib/api/types";
import { computeStageProgressSpans } from "../../../lib/geo/camera";
import { formatDistance } from "../../../lib/geo/format";
import {
  computePhotoStopTotalDurationS,
  evaluateTimelineSchedule,
  type MatchedPhoto,
} from "../../../lib/geo/photos";
import type { TimelineStage } from "../../../lib/geo/timeline";
import { useEditorStore } from "../../../lib/state/editor-store";
import {
  ACTIVITY_ICON_LIST,
  ActivityIcon,
  getActivityIconMeta,
  normalizeActivityType,
  type ActivityType,
} from "../../icons";
import {
  QUICK_PACE_OPTIONS,
  STAGE_COLOR_SWATCHES,
  STAGE_FOCUS_PRESETS,
  TRANSITION_OPTIONS,
} from "./constants";
import {
  buildDefaultSplitName,
  formatSpeedMultiplier,
  formatStageFocusBadge,
} from "./format";

interface StageEditorFormProps {
  stage: StageOut;
  stages: readonly StageOut[];
  matchedPhotos: readonly MatchedPhoto[];
  spec: RenderSpecV2;
  busyAction: string | null;
  onSave: (draft: {
    name: string;
    day: string;
    trimStart: string;
    trimEnd: string;
    activityType: ActivityType;
  }) => void;
  onClearTrim: () => void;
  onDelete: () => void;
  onSplitStage: (payload: StageSplitRequest) => Promise<string | null>;
  onStageColorChange: (stageId: string, colorHex: string) => void;
  onStageTransitionChange: (stageId: string, transition: TransitionIcon) => void;
  onStageCameraOverrideChange?: (stageId: string, override: StageCameraOverride | null) => void;
  onStageSettlementLabelModeChange?: (stageId: string, mode: SettlementLabelMode | null) => void;
}

export function StageEditorForm({
  stage,
  stages,
  matchedPhotos,
  spec,
  busyAction,
  onSave,
  onClearTrim,
  onDelete,
  onSplitStage,
  onStageColorChange,
  onStageTransitionChange,
  onStageCameraOverrideChange,
  onStageSettlementLabelModeChange,
}: StageEditorFormProps) {
  const [draftName, setDraftName] = useState(stage.name);
  const [draftDay, setDraftDay] = useState(String(stage.day_index));
  const [draftActivityType, setDraftActivityType] = useState<ActivityType>(() =>
    normalizeActivityType(stage.activity_type),
  );
  const [draftTrimStart, setDraftTrimStart] = useState(
    stage.trim_start_s !== null ? String(stage.trim_start_s) : "",
  );
  const [draftTrimEnd, setDraftTrimEnd] = useState(
    stage.trim_end_s !== null ? String(stage.trim_end_s) : "",
  );

  const minSplitM = Math.max(1, Math.round(stage.distance_m * 0.05));
  const maxSplitM = Math.max(minSplitM, Math.round(stage.distance_m * 0.95));
  const [splitDistanceM, setSplitDistanceM] = useState(() =>
    Math.min(maxSplitM, Math.max(minSplitM, Math.round(stage.distance_m * 0.5))),
  );
  const [part1Name, setPart1Name] = useState(() =>
    buildDefaultSplitName(stage.name, " (Part 1)"),
  );
  const [part2Name, setPart2Name] = useState(() =>
    buildDefaultSplitName(stage.name, " (Part 2)"),
  );
  const [playheadNotice, setPlayheadNotice] = useState<string | null>(null);
  const [splitError, setSplitError] = useState<string | null>(null);

  const currentOverride = spec.stage_camera_overrides?.[stage.id];
  const focusMode: StageFocusMode = currentOverride?.focus_mode ?? "auto";
  const targetZoom: number | null = currentOverride?.target_zoom ?? null;
  const speedMultiplier: number = currentOverride?.speed_multiplier ?? 1.0;
  const transitionMargin: number = currentOverride?.transition_margin ?? 0.02;

  function applyFocusPreset(mode: StageFocusMode) {
    if (!onStageCameraOverrideChange) {
      return;
    }
    if (mode === "auto") {
      onStageCameraOverrideChange(stage.id, null);
      return;
    }
    if (mode === "close") {
      onStageCameraOverrideChange(stage.id, {
        focus_mode: "close",
        target_zoom: 13.8,
        speed_multiplier: 0.7,
        transition_margin: transitionMargin,
      });
      return;
    }
    if (mode === "street") {
      onStageCameraOverrideChange(stage.id, {
        focus_mode: "street",
        target_zoom: 15.8,
        speed_multiplier: 0.2,
        transition_margin: transitionMargin,
      });
      return;
    }
    onStageCameraOverrideChange(stage.id, {
      focus_mode: "custom",
      target_zoom: targetZoom ?? 15.0,
      speed_multiplier: speedMultiplier,
      transition_margin: transitionMargin,
    });
  }

  function handleUseCurrentPlayhead() {
    const state = useEditorStore.getState();
    const lightweightStages: TimelineStage[] = [...stages]
      .sort((a, b) => a.stage_order - b.stage_order)
      .map((s) => ({
        id: s.id,
        name: s.name,
        dayIndex: s.day_index,
        stageOrder: s.stage_order,
        activityType: normalizeActivityType(s.activity_type),
        color: spec.stage_colors[s.id] ?? spec.track_color,
        transition: spec.stage_transitions[s.id] ?? "none",
        distanceM: s.distance_m,
        elevationGainM: s.elevation_gain_m,
        movingSeconds: s.moving_seconds,
        elapsedSeconds: s.elapsed_seconds,
        hasTimestamps: s.has_timestamps,
        points: [],
      }));
    const effectiveDurationS = computePhotoStopTotalDurationS(
      spec,
      matchedPhotos,
      lightweightStages,
      state.previewWatermark,
    );
    const { progressRatio } = evaluateTimelineSchedule(
      lightweightStages,
      matchedPhotos,
      spec,
      state.currentTimeRatio * effectiveDurationS,
      effectiveDurationS,
      state.previewWatermark,
    );
    const spans = computeStageProgressSpans(lightweightStages, spec);
    const span = spans.find((s) => s.stageId === stage.id);
    if (
      !span ||
      (spans.length > 1 &&
        (progressRatio < span.startProgress - 1e-6 ||
          progressRatio > span.endProgress + 1e-6))
    ) {
      setPlayheadNotice("Playhead is currently on another stage.");
      return;
    }
    const spanLen = span.endProgress - span.startProgress;
    const localFrac = spanLen > 1e-9 ? (progressRatio - span.startProgress) / spanLen : 0.5;
    const rawDist = stage.distance_m * localFrac;
    const clampedDist = Math.min(maxSplitM, Math.max(minSplitM, rawDist));
    setSplitDistanceM(Math.round(clampedDist));
    setPlayheadNotice(null);
  }

  async function handleSplitClick() {
    setSplitError(null);
    setPlayheadNotice(null);
    const errMessage = await onSplitStage({
      split_distance_m: splitDistanceM,
      part1_name: part1Name.trim() || buildDefaultSplitName(stage.name, " (Part 1)"),
      part2_name: part2Name.trim() || buildDefaultSplitName(stage.name, " (Part 2)"),
    });
    if (errMessage) {
      setSplitError(errMessage);
    }
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        onSave({
          name: draftName,
          day: draftDay,
          trimStart: draftTrimStart,
          trimEnd: draftTrimEnd,
          activityType: draftActivityType,
        });
      }}
      className="space-y-3 rounded-lg border border-border bg-canvas/80 p-3 text-xs"
    >
      <div className="flex items-center justify-between">
        <span className="font-semibold text-ink">Stage properties</span>
        <button
          type="button"
          disabled={busyAction !== null}
          onClick={onDelete}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] text-coral-accent hover:bg-coral-accent/15"
        >
          <Trash2 className="h-3 w-3" aria-hidden="true" />
          <span>Delete</span>
        </button>
      </div>

      <label className="block space-y-1">
        <span className="text-[11px] text-ink-muted">Stage name</span>
        <input
          type="text"
          value={draftName}
          onChange={(e) => setDraftName(e.currentTarget.value)}
          className="w-full rounded border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
        />
      </label>

      <div className="grid grid-cols-2 gap-2">
        <label className="block space-y-1">
          <span className="text-[11px] text-ink-muted">Day index</span>
          <input
            type="number"
            min={1}
            max={365}
            value={draftDay}
            onChange={(e) => setDraftDay(e.currentTarget.value)}
            className="w-full rounded border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
          />
        </label>

        <label className="block space-y-1">
          <span className="text-[11px] text-ink-muted">End stop icon</span>
          <select
            value={spec.stage_transitions[stage.id] ?? "none"}
            onChange={(e) =>
              onStageTransitionChange(stage.id, e.currentTarget.value as TransitionIcon)
            }
            className="w-full rounded border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
          >
            {TRANSITION_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11px]">
          <span className="text-ink-muted">Activity type</span>
          <span className="font-medium text-ink">
            {getActivityIconMeta(draftActivityType).label}
          </span>
        </div>
        <div
          role="group"
          aria-label="Stage activity type"
          className="grid grid-cols-7 gap-1"
        >
          {ACTIVITY_ICON_LIST.map((item) => {
            const active = draftActivityType === item.type;
            return (
              <button
                key={item.type}
                type="button"
                aria-label={item.label}
                aria-pressed={active}
                title={item.label}
                onClick={() => setDraftActivityType(item.type)}
                className={`flex flex-col items-center justify-center rounded border p-1.5 transition-colors ${
                  active
                    ? "border-sky-accent bg-sky-accent/15 text-ink"
                    : "border-border bg-elevated/60 text-ink-muted hover:border-border/90 hover:text-ink"
                }`}
              >
                <ActivityIcon
                  type={item.type}
                  size={15}
                  accentColor={active ? item.accentColor : "currentColor"}
                  duotoneOpacity={active ? 0.28 : 0.15}
                />
              </button>
            );
          })}
        </div>
      </div>

      <div className="space-y-1">
        <span className="text-[11px] text-ink-muted">Stage route color</span>
        <div className="flex items-center gap-1.5">
          {STAGE_COLOR_SWATCHES.map((swatch) => {
            const current = spec.stage_colors[stage.id] ?? spec.track_color;
            return (
              <button
                key={swatch}
                type="button"
                aria-label={`Color ${swatch}`}
                onClick={() => onStageColorChange(stage.id, swatch)}
                className={`h-5 w-5 rounded-full border ${
                  current.toLowerCase() === swatch.toLowerCase()
                    ? "border-white ring-1 ring-sky-accent"
                    : "border-border"
                }`}
                style={{ backgroundColor: swatch }}
              />
            );
          })}
          <input
            type="color"
            aria-label="Custom stage color"
            value={spec.stage_colors[stage.id] ?? spec.track_color}
            onChange={(e) => onStageColorChange(stage.id, e.currentTarget.value)}
            className="h-6 w-7 cursor-pointer rounded border border-border bg-transparent p-0"
          />
        </div>
      </div>

      {onStageSettlementLabelModeChange && (
        <label className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
          Stage place labels
          <select
            className="rounded border border-border bg-elevated px-2 py-1 text-ink"
            value={spec.stage_settlement_label_modes[stage.id] ?? "inherit"}
            onChange={(e) => {
              const mode = e.currentTarget.value;
              onStageSettlementLabelModeChange(stage.id, mode === "uniform" || mode === "follow_zoom" ? mode : null);
            }}
          >
            <option value="inherit">Use trip setting</option>
            <option value="uniform">Uniform across zoom levels</option>
            <option value="follow_zoom">Follow map zoom</option>
          </select>
        </label>
      )}

      <div
        data-testid="stage-camera-focus-section"
        className="space-y-2.5 border-t border-border/70 pt-2.5"
      >
        <div className="flex items-center justify-between text-[11px] text-ink-muted">
          <span className="inline-flex items-center gap-1 font-medium text-ink">
            <Focus className="h-3 w-3 text-sky-accent" aria-hidden="true" />
            <span>Camera focus &amp; pace</span>
          </span>
          {focusMode !== "auto" ? (
            <span className="tabular-telemetry text-[10px] text-sky-accent">
              {formatStageFocusBadge({
                focus_mode: focusMode,
                target_zoom: targetZoom,
                speed_multiplier: speedMultiplier,
                transition_margin: transitionMargin,
              })}
            </span>
          ) : null}
        </div>

        <div
          role="group"
          aria-label="Stage camera focus presets"
          className="grid grid-cols-2 gap-1.5"
        >
          {STAGE_FOCUS_PRESETS.map((preset) => {
            const active = focusMode === preset.mode;
            return (
              <button
                key={preset.mode}
                type="button"
                aria-pressed={active}
                onClick={() => applyFocusPreset(preset.mode)}
                className={`rounded-md border px-2 py-1.5 text-left transition-colors ${
                  active
                    ? "border-sky-accent bg-sky-accent/15 text-ink"
                    : "border-border bg-elevated/60 text-ink-muted hover:text-ink"
                }`}
              >
                <div className="text-[11px] font-semibold leading-tight">{preset.label}</div>
                <div className="tabular-telemetry mt-0.5 text-[9px] leading-tight opacity-75">
                  {preset.hint}
                </div>
              </button>
            );
          })}
        </div>

        <div className="space-y-2 rounded-md border border-border/70 bg-elevated/35 p-2">
          <div className="space-y-1">
            <div className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
              <span>Target zoom</span>
              <div className="flex items-center gap-1.5">
                <span className="tabular-telemetry text-ink">
                  {targetZoom !== null ? targetZoom.toFixed(1) : "Auto"}
                </span>
                <button
                  type="button"
                  data-testid="stage-target-zoom-auto-toggle"
                  aria-label="Toggle automatic target zoom"
                  aria-pressed={targetZoom === null}
                  onClick={() => {
                    if (!onStageCameraOverrideChange) return;
                    if (targetZoom !== null) {
                      if (Math.abs(speedMultiplier - 1.0) < 1e-6) {
                        onStageCameraOverrideChange(stage.id, null);
                      } else {
                        onStageCameraOverrideChange(stage.id, {
                          focus_mode: "custom",
                          target_zoom: null,
                          speed_multiplier: speedMultiplier,
                          transition_margin: transitionMargin,
                        });
                      }
                    } else {
                      onStageCameraOverrideChange(stage.id, {
                        focus_mode: "custom",
                        target_zoom: 15.8,
                        speed_multiplier: speedMultiplier,
                        transition_margin: transitionMargin,
                      });
                    }
                  }}
                  className={`rounded border px-1.5 py-0.5 text-[10px] font-medium transition-colors ${
                    targetZoom === null
                      ? "border-sky-accent bg-sky-accent/15 text-sky-accent"
                      : "border-border bg-elevated text-ink-muted hover:text-ink"
                  }`}
                >
                  Auto
                </button>
              </div>
            </div>
            <input
              type="range"
              aria-label="Stage target zoom"
              min={5}
              max={17.5}
              step={0.1}
              value={targetZoom ?? 14.0}
              onChange={(e) => {
                const nextZoom = Number(e.currentTarget.value);
                onStageCameraOverrideChange?.(stage.id, {
                  focus_mode: "custom",
                  target_zoom: nextZoom,
                  speed_multiplier: speedMultiplier,
                  transition_margin: transitionMargin,
                });
              }}
              className="w-full accent-sky-accent"
            />
            <div className="text-[10px] text-ink-muted/80">15.5+ = street level</div>
          </div>

          <div className="space-y-1">
            <div className="flex items-center justify-between text-[11px] text-ink-muted">
              <span>Playback pace</span>
              <span className="tabular-telemetry text-ink">
                {formatSpeedMultiplier(speedMultiplier)}
              </span>
            </div>
            <input
              type="range"
              aria-label="Stage playback speed"
              min={0.05}
              max={3.0}
              step={0.05}
              value={speedMultiplier}
              onChange={(e) => {
                const nextSpeed = Number(e.currentTarget.value);
                onStageCameraOverrideChange?.(stage.id, {
                  focus_mode: "custom",
                  target_zoom: targetZoom,
                  speed_multiplier: nextSpeed,
                  transition_margin: transitionMargin,
                });
              }}
              className="w-full accent-sky-accent"
            />
            <div
              role="group"
              aria-label="Quick playback pace presets"
              className="grid grid-cols-6 gap-1 pt-0.5"
            >
              {QUICK_PACE_OPTIONS.map((pace) => {
                const active = Math.abs(speedMultiplier - pace) < 1e-6;
                return (
                  <button
                    key={pace}
                    type="button"
                    data-testid={`stage-pace-chip-${pace}`}
                    aria-pressed={active}
                    onClick={() =>
                      onStageCameraOverrideChange?.(stage.id, {
                        focus_mode: "custom",
                        target_zoom: targetZoom,
                        speed_multiplier: pace,
                        transition_margin: transitionMargin,
                      })
                    }
                    className={`tabular-telemetry rounded border px-1 py-0.5 text-[10px] font-medium transition-colors ${
                      active
                        ? "border-sky-accent bg-sky-accent/15 text-sky-accent"
                        : "border-border bg-elevated text-ink-muted hover:text-ink"
                    }`}
                  >
                    {pace}×
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      <div className="space-y-1.5 border-t border-border/70 pt-2">
        <div className="flex items-center justify-between text-[11px] text-ink-muted">
          <span className="inline-flex items-center gap-1">
            <Scissors className="h-3 w-3" aria-hidden="true" />
            <span>Non-destructive trim (s)</span>
          </span>
          {stage.trim_start_s !== null || stage.trim_end_s !== null ? (
            <button
              type="button"
              onClick={onClearTrim}
              className="text-[10px] text-sky-accent hover:underline"
            >
              Clear trim
            </button>
          ) : null}
        </div>

        <div className="grid grid-cols-2 gap-2">
          <input
            type="number"
            min={0}
            step="1"
            placeholder="Start (s)"
            aria-label="Trim start seconds"
            value={draftTrimStart}
            onChange={(e) => setDraftTrimStart(e.currentTarget.value)}
            className="w-full rounded border border-border bg-elevated px-2 py-1 text-xs text-ink placeholder:text-ink-muted/50 focus:border-sky-accent focus:outline-none"
          />
          <input
            type="number"
            min={1}
            step="1"
            placeholder="End (s)"
            aria-label="Trim end seconds"
            value={draftTrimEnd}
            onChange={(e) => setDraftTrimEnd(e.currentTarget.value)}
            className="w-full rounded border border-border bg-elevated px-2 py-1 text-xs text-ink placeholder:text-ink-muted/50 focus:border-sky-accent focus:outline-none"
          />
        </div>
      </div>

      <button
        type="submit"
        disabled={busyAction !== null}
        className="w-full rounded-md bg-elevated border border-border py-1.5 text-xs font-medium text-ink hover:border-sky-accent/60 hover:text-sky-accent transition-colors disabled:opacity-50"
      >
        {busyAction === `update-${stage.id}` ? "Applying..." : "Apply stage changes"}
      </button>

      <div
        data-testid="stage-split-section"
        className="space-y-2 border-t border-border/70 pt-2.5"
      >
        <div className="flex items-center justify-between gap-2 text-[11px]">
          <span className="inline-flex items-center gap-1 font-medium text-ink">
            <Scissors className="h-3 w-3 text-sky-accent" aria-hidden="true" />
            <span>Split stage</span>
          </span>
          <button
            type="button"
            data-testid="stage-split-use-playhead"
            disabled={busyAction !== null || stage.distance_m <= 0}
            onClick={handleUseCurrentPlayhead}
            className="rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] font-medium text-ink-muted hover:border-sky-accent/60 hover:text-sky-accent transition-colors disabled:opacity-50"
          >
            Use current playhead
          </button>
        </div>

        <div className="space-y-1">
          <input
            type="range"
            aria-label="Split distance"
            data-testid="stage-split-slider"
            min={minSplitM}
            max={maxSplitM}
            step={1}
            value={splitDistanceM}
            onChange={(e) => {
              setSplitDistanceM(Number(e.currentTarget.value));
              setPlayheadNotice(null);
            }}
            className="w-full accent-sky-accent"
          />
          <div
            data-testid="stage-split-readout"
            className="tabular-telemetry text-[10px] text-ink-muted"
          >
            Part 1: {formatDistance(splitDistanceM, spec.units)} · Part 2:{" "}
            {formatDistance(Math.max(0, stage.distance_m - splitDistanceM), spec.units)}
          </div>
        </div>

        {playheadNotice ? (
          <div
            data-testid="stage-split-playhead-notice"
            className="rounded border border-amber-accent/35 bg-amber-accent/10 px-2 py-1 text-[10px] text-amber-accent"
          >
            {playheadNotice}
          </div>
        ) : null}

        <div className="grid grid-cols-2 gap-1.5">
          <input
            type="text"
            aria-label="Part 1 stage name"
            maxLength={200}
            value={part1Name}
            onChange={(e) => setPart1Name(e.currentTarget.value)}
            placeholder={`${stage.name} (Part 1)`}
            className="w-full rounded border border-border bg-elevated px-2 py-1 text-[11px] text-ink placeholder:text-ink-muted/50 focus:border-sky-accent focus:outline-none"
          />
          <input
            type="text"
            aria-label="Part 2 stage name"
            maxLength={200}
            value={part2Name}
            onChange={(e) => setPart2Name(e.currentTarget.value)}
            placeholder={`${stage.name} (Part 2)`}
            className="w-full rounded border border-border bg-elevated px-2 py-1 text-[11px] text-ink placeholder:text-ink-muted/50 focus:border-sky-accent focus:outline-none"
          />
        </div>

        {splitError ? (
          <div
            role="alert"
            data-testid="stage-split-error"
            className="rounded border border-coral-accent/40 bg-coral-accent/10 px-2 py-1 text-[11px] text-ink"
          >
            {splitError}
          </div>
        ) : null}

        <button
          type="button"
          data-testid="stage-split-submit"
          disabled={busyAction !== null || stage.point_count < 4 || stage.distance_m <= 0}
          onClick={() => void handleSplitClick()}
          className="inline-flex w-full items-center justify-center gap-1.5 rounded-md border border-sky-accent/50 bg-sky-accent/10 py-1.5 text-xs font-medium text-sky-accent hover:bg-sky-accent/20 transition-colors disabled:opacity-50"
        >
          {busyAction === `split-${stage.id}` ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <Scissors className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          <span>{busyAction === `split-${stage.id}` ? "Splitting..." : "Split stage"}</span>
        </button>
      </div>
    </form>
  );
}
