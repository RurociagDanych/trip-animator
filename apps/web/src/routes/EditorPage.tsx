import { useQueries, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Link, useBlocker, useNavigate, useParams } from "@tanstack/react-router";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Download,
  Film,
  Loader2,
  Redo2,
  RefreshCw,
  Save,
  Undo2,
} from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { AuditLogDrawer } from "../components/editor/AuditLogDrawer";
import { EditorPlaybackDock } from "../components/editor/EditorPlaybackDock";
import { InspectorPanel } from "../components/editor/InspectorPanel";
import { SharePopover } from "../components/editor/SharePopover";
import { StageSidebar } from "../components/editor/StageSidebar";
import { StravaPickerModal } from "../components/editor/StravaPickerModal";
import { AppHeader } from "../components/layout/AppHeader";
import { ApiError } from "../lib/api/client";
import {
  authApi,
  photosApi,
  projectsApi,
  stagesApi,
  systemApi,
  telemetryApi,
} from "../lib/api/endpoints";
import type {
  CameraKeyframe,
  ClimbHighlightOut,
  DirectorPreset,
  ProjectDetailOut,
  ProjectHighlightsOut,
  ProjectKpisOut,
  ProjectPhotoOut,
  PublicConfigOut,
  SessionInfoOut,
  TelemetryChartOut,
  TelemetryChartPoint,
  TelemetryGeometryFeature,
  TelemetryTimelineOut,
} from "../lib/api/types";
import { usesWeatherMetric } from "../lib/api/types";
import { generateDirectorKeyframes } from "../lib/geo/director";
import { useMarkedTrailsBuildState } from "../lib/geo/marked-trails";
import { parseResolutionPreset } from "../lib/geo/format";
import {
  computeJourneyDurationS,
  computePhotoStopTotalDurationS,
  evaluateTimelineSchedule,
  matchPhotosToTimeline,
} from "../lib/geo/photos";
import {
  buildTimelineFromProject,
  buildUniformStageCameraOverrides,
  computeUniformAdaptiveZoom,
} from "../lib/geo/timeline";
import { useEditorStore } from "../lib/state/editor-store";
import { useWeatherSync } from "../lib/query/useWeatherSync";
import { weatherQueryKey } from "../lib/query/weather-queries";

const EMPTY_CLIMBS: readonly ClimbHighlightOut[] = [];
const EMPTY_CHART_POINTS: readonly TelemetryChartPoint[] = [];

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
    return true;
  }
  if (target.isContentEditable) {
    return true;
  }
  return Boolean(target.closest("[role='dialog']"));
}

interface StageGeometrySummary {
  features: TelemetryGeometryFeature[];
  pendingCount: number;
  errorCount: number;
}

// Module-level so useQueries only re-runs it when a query result changes.
function combineStageGeometry(
  results: readonly UseQueryResult<TelemetryGeometryFeature>[],
): StageGeometrySummary {
  const features: TelemetryGeometryFeature[] = [];
  let pendingCount = 0;
  let errorCount = 0;
  for (const q of results) {
    if (q.data) features.push(q.data);
    if (q.isPending) pendingCount += 1;
    if (q.isError) errorCount += 1;
  }
  return { features, pendingCount, errorCount };
}

// The API client sets no request timeout, so this bounds how long a navigation waits on a save.
const SAVE_WAIT_LIMIT_MS = 15_000;

export function EditorPage() {
  const { projectId } = useParams({ from: "/projects/$projectId" });
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [stravaModalOpen, setStravaModalOpen] = useState(false);
  const [auditDrawerOpen, setAuditDrawerOpen] = useState(false);
  const autosaveTimerRef = useRef<number | null>(null);
  const saveInFlightRef = useRef<Promise<boolean> | null>(null);
  const urlProjectIdRef = useRef(projectId);

  useLayoutEffect(() => {
    urlProjectIdRef.current = projectId;
  }, [projectId]);

  useEffect(() => {
    const preventFileNavigation = (event: DragEvent) => {
      if (event.dataTransfer?.types && Array.from(event.dataTransfer.types).includes("Files")) {
        event.preventDefault();
      }
    };
    window.addEventListener("dragover", preventFileNavigation);
    window.addEventListener("drop", preventFileNavigation);
    return () => {
      window.removeEventListener("dragover", preventFileNavigation);
      window.removeEventListener("drop", preventFileNavigation);
    };
  }, []);

  const title = useEditorStore((s) => s.title);
  const revision = useEditorStore((s) => s.revision);
  const stages = useEditorStore((s) => s.stages);
  const storeProjectId = useEditorStore((s) => s.projectId);
  const spec = useEditorStore((s) => s.spec);
  const shareEnabled = useEditorStore((s) => s.shareEnabled);
  const shareSlug = useEditorStore((s) => s.shareSlug);
  const selectedStageId = useEditorStore((s) => s.selectedStageId);
  const inspectorSection = useEditorStore((s) => s.inspectorSection);
  const sidebarTab = useEditorStore((s) => s.sidebarTab);
  const pinModePhotoId = useEditorStore((s) => s.pinModePhotoId);
  const hasUnsavedChanges = useEditorStore((s) => s.hasUnsavedChanges);
  const isSaving = useEditorStore((s) => s.isSaving);
  const conflictError = useEditorStore((s) => s.conflictError);
  const previewWatermark = useEditorStore((s) => s.previewWatermark);
  const invalidSpecValues = useEditorStore((s) => s.invalidSpecValues);
  const canUndo = useEditorStore((s) => s.undoStack.length > 0);
  const canRedo = useEditorStore((s) => s.redoStack.length > 0);
  const hydrateProject = useEditorStore((s) => s.hydrateProject);
  const setShareState = useEditorStore((s) => s.setShareState);
  const setTitle = useEditorStore((s) => s.setTitle);
  const updateSpec = useEditorStore((s) => s.updateSpec);
  const updateStatisticsPanel = useEditorStore((s) => s.updateStatisticsPanel);
  const setStageColor = useEditorStore((s) => s.setStageColor);
  const setStageTransition = useEditorStore((s) => s.setStageTransition);
  const setStageCameraOverride = useEditorStore((s) => s.setStageCameraOverride);
  const selectStage = useEditorStore((s) => s.selectStage);
  const setInspectorSection = useEditorStore((s) => s.setInspectorSection);
  const setSidebarTab = useEditorStore((s) => s.setSidebarTab);
  const setPinModePhotoId = useEditorStore((s) => s.setPinModePhotoId);
  const setCurrentTimeRatio = useEditorStore((s) => s.setCurrentTimeRatio);
  const setPlaying = useEditorStore((s) => s.setPlaying);
  const togglePlaying = useEditorStore((s) => s.togglePlaying);
  const setPreviewWatermark = useEditorStore((s) => s.setPreviewWatermark);
  const undo = useEditorStore((s) => s.undo);
  const redo = useEditorStore((s) => s.redo);
  const markSaving = useEditorStore((s) => s.markSaving);
  const markSaved = useEditorStore((s) => s.markSaved);
  const setConflictError = useEditorStore((s) => s.setConflictError);

  const sessionQuery = useQuery<SessionInfoOut>({
    queryKey: ["auth", "me"],
    queryFn: ({ signal }) => authApi.me(signal),
    staleTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    retry: false,
  });

  const projectQuery = useQuery<ProjectDetailOut>({
    queryKey: ["projects", projectId],
    queryFn: ({ signal }) => projectsApi.get(projectId, signal),
    retry: false,
  });

  // The URL spelling of the id can differ from the canonical id the store holds.
  const storeMatchesProject = storeProjectId !== null && storeProjectId === projectQuery.data?.id;

  const stageGeometryResult = useQueries({
    combine: combineStageGeometry,
    queries: stages.map((stage) => ({
      queryKey: [
        "projects",
        projectId,
        "stage-geometry",
        stage.id,
        stage.point_count,
        stage.trim_start_s,
        stage.trim_end_s,
        "medium",
      ],
      queryFn: ({ signal }: { signal?: AbortSignal }) =>
        telemetryApi.stageGeometry(projectId, stage.id, { lod: "medium", signal }),
      staleTime: Infinity,
      retry: 2,
      enabled: storeMatchesProject,
    })),
  });

  const chartQuery = useQuery<TelemetryChartOut>({
    queryKey: ["projects", projectId, "chart"],
    queryFn: ({ signal }) => telemetryApi.chart(projectId, { maxPoints: 1200, signal }),
    enabled: Boolean(projectQuery.data),
    retry: false,
  });

  const timelineQuery = useQuery<TelemetryTimelineOut>({
    queryKey: [
      "projects",
      projectId,
      "timeline",
      stages.map((s) => [s.id, s.point_count, s.trim_start_s, s.trim_end_s]),
    ],
    queryFn: ({ signal }) => telemetryApi.timeline(projectId, { signal }),
    enabled: storeMatchesProject,
    staleTime: Infinity,
    retry: false,
  });

  const kpisQuery = useQuery<ProjectKpisOut>({
    queryKey: ["projects", projectId, "kpis"],
    queryFn: ({ signal }) => telemetryApi.kpis(projectId, signal),
    enabled: Boolean(projectQuery.data),
    retry: false,
  });

  const highlightsQuery = useQuery<ProjectHighlightsOut>({
    queryKey: ["projects", projectId, "highlights"],
    queryFn: ({ signal }) => telemetryApi.highlights(projectId, signal),
    enabled: Boolean(projectQuery.data) && stages.length > 0,
    retry: false,
  });

  const photosQuery = useQuery<ProjectPhotoOut[]>({
    queryKey: ["projects", projectId, "photos"],
    queryFn: ({ signal }) => photosApi.list(projectId, signal),
    enabled: Boolean(projectQuery.data),
    retry: false,
  });

  const weatherSelected = usesWeatherMetric(spec.statistics_panels);
  const weatherStagesKey = useMemo(
    () =>
      JSON.stringify(
        stages.map((s) => [s.id, s.point_count, s.trim_start_s, s.trim_end_s, s.distance_m]),
      ),
    [stages],
  );
  const { weatherQuery, viewState: weatherSync } = useWeatherSync(
    projectId,
    Boolean(projectQuery.data),
    { weatherSelected, stagesKey: weatherStagesKey },
  );

  const publicConfigQuery = useQuery<PublicConfigOut>({
    queryKey: ["system", "public-config"],
    queryFn: ({ signal }) => systemApi.publicConfig(signal),
    retry: false,
    staleTime: 60_000,
  });
  const { availability: markedTrailsAvailability, build: markedTrailsBuild } =
    useMarkedTrailsBuildState(publicConfigQuery.data?.marked_trails_base_url);

  useEffect(() => {
    if (
      sessionQuery.isError &&
      sessionQuery.error instanceof ApiError &&
      sessionQuery.error.status === 401
    ) {
      void navigate({ to: "/login" });
    }
  }, [sessionQuery.isError, sessionQuery.error, navigate]);

  // Layout effect so the previous project's state is cleared before paint and before
  // the hydrate effect below runs for cached data of the new project.
  useLayoutEffect(() => {
    const prev = useEditorStore.getState();
    if (prev.projectId === null || prev.projectId === projectId) {
      return;
    }
    if (autosaveTimerRef.current !== null) {
      window.clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    useEditorStore.getState().resetEditor();
  }, [projectId]);

  useEffect(() => {
    if (projectQuery.data) {
      hydrateProject(projectQuery.data);
    }
  }, [projectQuery.data, hydrateProject]);

  const performSave = useCallback(async (): Promise<boolean> => {
    const state = useEditorStore.getState();
    if (!state.projectId || !state.hasUnsavedChanges) {
      // Nothing unsaved means nothing to lose, even if an old conflict flag is still set.
      return true;
    }
    if (state.conflictError) {
      return false;
    }

    const savedId = state.projectId;
    // Queries are keyed by the URL id, which can differ in case from the canonical store id.
    const queryId = urlProjectIdRef.current;
    markSaving(true);
    try {
      const updated = await projectsApi.update(savedId, {
        revision: state.revision,
        title: state.title.trim() || "Untitled trip",
        settings: state.spec,
      });
      const current = useEditorStore.getState();
      if (current.projectId === savedId && updated.revision <= current.revision) {
        // An out-of-order response must not roll the cache or the store back to older server state.
        markSaving(false);
        return true;
      }
      queryClient.setQueryData(["projects", queryId], updated);
      void queryClient.invalidateQueries({ queryKey: ["projects", queryId, "audit"] });
      if (current.projectId === savedId) {
        // The store replaces spec immutably on every edit, so identity shows edits made mid-request.
        markSaved(updated.revision, current.title !== state.title || current.spec !== state.spec);
      }
      return true;
    } catch (err) {
      if (useEditorStore.getState().projectId === savedId) {
        setConflictError(err instanceof ApiError ? err.message : "Autosave failed.");
      }
      return false;
    }
  }, [markSaving, markSaved, setConflictError, queryClient]);

  const runSerialized = useCallback((task: () => Promise<boolean>): Promise<boolean> => {
    const previous = saveInFlightRef.current;
    const next = (async () => {
      if (previous) {
        await previous;
      }
      return task();
    })();
    saveInFlightRef.current = next;
    const release = () => {
      if (saveInFlightRef.current === next) {
        saveInFlightRef.current = null;
      }
    };
    void next.then(release, release);
    return next;
  }, []);

  const flushSave = useCallback((): Promise<boolean> => {
    if (autosaveTimerRef.current !== null) {
      window.clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    return runSerialized(performSave);
  }, [performSave, runSerialized]);

  const blockerDecisionRef = useRef<Promise<boolean> | null>(null);

  useBlocker({
    shouldBlockFn: ({ next }) => {
      if (next.pathname === "/login") {
        return false;
      }
      if (blockerDecisionRef.current) {
        return blockerDecisionRef.current;
      }
      const decision = (async () => {
        let timer: number | undefined;
        const timeout = new Promise<"timeout">((resolve) => {
          timer = window.setTimeout(() => resolve("timeout"), SAVE_WAIT_LIMIT_MS);
        });
        try {
          const result = await Promise.race([flushSave(), timeout]);
          if (result === true) {
            return false;
          }
          if (result === "timeout") {
            return !window.confirm("Your changes are still saving. Leave anyway?");
          }
          return !window.confirm("Your latest changes could not be saved. Leave anyway?");
        } finally {
          window.clearTimeout(timer);
        }
      })();
      blockerDecisionRef.current = decision;
      const clear = () => {
        if (blockerDecisionRef.current === decision) {
          blockerDecisionRef.current = null;
        }
      };
      void decision.then(clear, clear);
      return decision;
    },
    enableBeforeUnload: () => useEditorStore.getState().hasUnsavedChanges,
  });

  useEffect(() => {
    if (!hasUnsavedChanges || conflictError || !projectQuery.data) {
      return;
    }
    autosaveTimerRef.current = window.setTimeout(() => {
      void flushSave();
    }, 1200);

    return () => {
      if (autosaveTimerRef.current !== null) {
        window.clearTimeout(autosaveTimerRef.current);
        autosaveTimerRef.current = null;
      }
    };
  }, [hasUnsavedChanges, conflictError, title, spec, projectQuery.data, flushSave]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (stravaModalOpen || auditDrawerOpen || isEditableElement(event.target)) {
        return;
      }

      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        if (event.shiftKey) {
          redo();
        } else {
          undo();
        }
        return;
      }

      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "y") {
        event.preventDefault();
        redo();
        return;
      }

      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }

      if (event.code === "Space" || event.key === " ") {
        event.preventDefault();
        togglePlaying();
        return;
      }

      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const delta = (event.shiftKey ? 0.1 : 0.02) * (event.key === "ArrowLeft" ? -1 : 1);
        const cur = useEditorStore.getState().currentTimeRatio;
        setPlaying(false);
        setCurrentTimeRatio(cur + delta);
        return;
      }

      if (event.key === "Home") {
        event.preventDefault();
        setPlaying(false);
        setCurrentTimeRatio(0);
        return;
      }

      if (event.key === "End") {
        event.preventDefault();
        setPlaying(false);
        setCurrentTimeRatio(1);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    stravaModalOpen,
    auditDrawerOpen,
    togglePlaying,
    setPlaying,
    setCurrentTimeRatio,
    undo,
    redo,
  ]);

  async function handleReloadServerVersion() {
    setConflictError(null);
    const fresh = await projectQuery.refetch();
    if (fresh.data) {
      hydrateProject(fresh.data);
    }
  }

  const overwriteWithLocalEdits = useCallback(async (): Promise<boolean> => {
    const savedId = useEditorStore.getState().projectId ?? projectId;
    const queryId = urlProjectIdRef.current;
    setConflictError(null);
    markSaving(true);
    try {
      const latest = await projectsApi.get(savedId);
      const state = useEditorStore.getState();
      const updated = await projectsApi.update(savedId, {
        revision: latest.revision,
        title: state.title.trim() || latest.title,
        settings: state.spec,
      });
      queryClient.setQueryData(["projects", queryId], updated);
      void queryClient.invalidateQueries({ queryKey: ["projects", queryId, "audit"] });
      if (useEditorStore.getState().projectId === savedId) {
        markSaved(updated.revision);
      }
      return true;
    } catch (err) {
      if (useEditorStore.getState().projectId === savedId) {
        setConflictError(err instanceof ApiError ? err.message : "Failed to overwrite project.");
      }
      return false;
    }
  }, [projectId, markSaving, markSaved, setConflictError, queryClient]);

  function handleForceOverwrite() {
    return runSerialized(overwriteWithLocalEdits);
  }

  const refreshProjectAndTelemetry = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["projects", projectId], exact: true }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "chart"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "timeline"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "kpis"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "highlights"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "photos"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "audit"] }),
      queryClient.invalidateQueries({ queryKey: weatherQueryKey(projectId) }),
    ]);
  }, [queryClient, projectId]);

  const refreshPhotos = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "photos"] }),
      queryClient.invalidateQueries({ queryKey: ["projects", projectId, "audit"] }),
    ]);
  }, [queryClient, projectId]);

  const resolvedFeatures = stageGeometryResult.features;
  const { pendingCount, errorCount } = stageGeometryResult;

  const geometryStatus = useMemo(
    () => ({
      pendingCount,
      errorCount,
      onRetryFailed: () => {
        void queryClient.refetchQueries({
          queryKey: ["projects", projectId, "stage-geometry"],
          type: "active",
          predicate: (q) => q.state.status === "error",
        });
      },
    }),
    [pendingCount, errorCount, queryClient, projectId],
  );

  const timelineStages = useMemo(
    () =>
      buildTimelineFromProject(
        stages,
        resolvedFeatures,
        chartQuery.data,
        spec,
        timelineQuery.data,
      ),
    [stages, resolvedFeatures, chartQuery.data, spec, timelineQuery.data],
  );

  const projectPhotos = useMemo(
    () => (Array.isArray(photosQuery.data) ? photosQuery.data : []),
    [photosQuery.data],
  );

  const matchedPhotos = useMemo(
    () =>
      matchPhotosToTimeline(projectPhotos, timelineStages, spec, (photoId, variant) =>
        photosApi.imageUrl(projectId, photoId, variant),
      ),
    [projectPhotos, timelineStages, spec, projectId],
  );

  const effectiveDurationS = useMemo(
    () => computePhotoStopTotalDurationS(spec, matchedPhotos, timelineStages, previewWatermark),
    [spec, matchedPhotos, timelineStages, previewWatermark],
  );
  const estimatedMovieDurationS = useMemo(
    () => computePhotoStopTotalDurationS(spec, matchedPhotos, timelineStages),
    [spec, matchedPhotos, timelineStages],
  );

  const localExportQueries = [chartQuery, timelineQuery, ...(spec.show_photos ? [photosQuery] : []),
    ...(spec.show_climb_callouts ? [highlightsQuery] : [])];
  const localExportUnavailableReason = stages.length === 0
    ? "Add at least one GPX or Strava stage before exporting."
    : geometryStatus.errorCount > 0 || localExportQueries.some((query) => query.isError)
      ? "Some project data could not load. Retry or use server export."
      : geometryStatus.pendingCount > 0 || localExportQueries.some((query) => query.isPending)
        ? "Waiting for project data…"
        : timelineStages.some((stage) => stage.points.length < 2)
          ? "Local export needs route geometry for every stage. Use server export instead."
          : null;

  const getCurrentProgress = useCallback(() => {
    const state = useEditorStore.getState();
    return evaluateTimelineSchedule(
      timelineStages,
      matchedPhotos,
      state.spec,
      state.currentTimeRatio * effectiveDurationS,
      effectiveDurationS,
      state.previewWatermark,
    ).progressRatio;
  }, [timelineStages, matchedPhotos, effectiveDurationS]);

  const handleCancelPinMode = useCallback(() => {
    setPinModePhotoId(null);
  }, [setPinModePhotoId]);

  const handleUpdateKeyframes = useCallback(
    (keyframes: CameraKeyframe[]) => {
      updateSpec({ director_preset: "none", camera_keyframes: keyframes });
    },
    [updateSpec],
  );

  const dayCount = useMemo(
    () => stages.reduce((acc, s) => Math.max(acc, s.day_index), 1),
    [stages],
  );

  const weatherStages = useMemo(
    () => stages.map((stage) => ({ id: stage.id, name: stage.name })),
    [stages],
  );

  const suggestedUniformStageZoom = useMemo(() => {
    if (
      geometryStatus.pendingCount > 0 ||
      !timelineStages.some((stage) => stage.points.length >= 2)
    ) {
      return undefined;
    }
    const { width, height } = parseResolutionPreset(spec.resolution);
    return computeUniformAdaptiveZoom(timelineStages, spec, {
      viewportWidth: width,
      viewportHeight: height,
      durationS: computeJourneyDurationS(spec, false),
      isPreview: false,
    });
  }, [geometryStatus.pendingCount, timelineStages, spec]);

  const handleApplyUniformStageZoom = useCallback(() => {
    if (stages.length === 0 || suggestedUniformStageZoom === undefined) {
      return;
    }
    updateSpec({
      stage_camera_overrides: buildUniformStageCameraOverrides(stages, suggestedUniformStageZoom),
    });
  }, [stages, suggestedUniformStageZoom, updateSpec]);

  const handleResetStageCameraOverrides = useCallback(() => {
    updateSpec({ stage_camera_overrides: {} });
  }, [updateSpec]);

  const handleMapPinClick = useCallback(
    async ([lon, lat]: [number, number]) => {
      if (!pinModePhotoId) return;
      try {
        await photosApi.pin(projectId, pinModePhotoId, { lat, lon });
        setPinModePhotoId(null);
        await refreshPhotos();
      } catch {
        setPinModePhotoId(null);
      }
    },
    [pinModePhotoId, projectId, setPinModePhotoId, refreshPhotos],
  );

  const handleTrimBrush = useCallback(
    async (startDistM: number, endDistM: number) => {
      const midDist = (startDistM + endDistM) / 2;
      const targetTimelineStage =
        timelineStages.find((st) => st.id === selectedStageId && st.points.length >= 2) ??
        timelineStages.find((st) => {
          if (st.points.length < 2) return false;
          const firstD = st.points[0]!.globalDistM;
          const lastD = st.points[st.points.length - 1]!.globalDistM;
          return midDist >= firstD && midDist <= lastD;
        }) ??
        timelineStages.find((st) => st.points.length >= 2);
      if (!targetTimelineStage) return;

      const pts = targetTimelineStage.points;
      const sampleElapsed = (distM: number): number => {
        if (distM <= pts[0]!.globalDistM) return pts[0]!.elapsedS;
        const last = pts[pts.length - 1]!;
        if (distM >= last.globalDistM) return last.elapsedS;
        for (let i = 1; i < pts.length; i++) {
          const a = pts[i - 1]!;
          const b = pts[i]!;
          if (distM <= b.globalDistM) {
            const span = b.globalDistM - a.globalDistM;
            const t = span > 0 ? (distM - a.globalDistM) / span : 0;
            return a.elapsedS + (b.elapsedS - a.elapsedS) * t;
          }
        }
        return last.elapsedS;
      };

      const rawStartS = Math.max(0, Math.round(sampleElapsed(startDistM)));
      const rawEndS = Math.max(rawStartS + 1, Math.round(sampleElapsed(endDistM)));
      try {
        await stagesApi.update(projectId, targetTimelineStage.id, {
          trim_start_s: rawStartS,
          trim_end_s: rawEndS,
        });
        await refreshProjectAndTelemetry();
      } catch {
      }
    },
    [timelineStages, selectedStageId, projectId, refreshProjectAndTelemetry],
  );

  const hasStages = stages.length > 0;
  const onTrimBrush = useCallback(
    (startM: number, endM: number) => void handleTrimBrush(startM, endM),
    [handleTrimBrush],
  );

  const handleApplyDirectorPreset = useCallback(
    (preset: DirectorPreset) => {
      if (preset === "none") {
        updateSpec({ director_preset: "none", camera_keyframes: [] });
        return;
      }
      const generated = generateDirectorKeyframes(preset, {
        stages: timelineStages,
        spec,
        climbs: highlightsQuery.data?.climbs ?? [],
        photos: matchedPhotos,
      });
      updateSpec({ director_preset: preset, camera_keyframes: generated });
    },
    [timelineStages, spec, highlightsQuery.data?.climbs, matchedPhotos, updateSpec],
  );

  const user = sessionQuery.data?.user ?? null;
  const stravaConnected = Boolean(
    user?.strava_connected ??
      (sessionQuery.data as { strava_connected?: boolean } | undefined)?.strava_connected,
  );
  const kpis = kpisQuery.data;

  async function handleLogout() {
    try {
      await authApi.logout();
    } finally {
      queryClient.clear();
      await navigate({ to: "/login" });
    }
  }

  if (projectQuery.isLoading) {
    return (
      <div className="flex min-h-screen flex-col bg-canvas text-ink">
        <AppHeader
          user={user}
          onLogout={user ? () => void handleLogout() : undefined}
          sectionLabel={`Project: ${projectId}`}
        />
        <div className="flex flex-1 items-center justify-center p-6">
          <div className="flex items-center gap-2 text-sm text-ink-muted">
            <Loader2 className="h-4 w-4 animate-spin text-sky-accent" aria-hidden="true" />
            <span>Loading project workspace...</span>
          </div>
        </div>
      </div>
    );
  }

  if (projectQuery.isError) {
    const isNotFound =
      projectQuery.error instanceof ApiError && projectQuery.error.status === 404;
    const errorMessage =
      projectQuery.error instanceof Error
        ? projectQuery.error.message
        : "Unable to load project.";

    return (
      <div className="flex min-h-screen flex-col bg-canvas text-ink">
        <AppHeader
          user={user}
          onLogout={user ? () => void handleLogout() : undefined}
          sectionLabel={`Project: ${projectId}`}
        />
        <div className="flex flex-1 items-center justify-center p-6">
          <div
            role="alert"
            className="max-w-md space-y-3 rounded-xl border border-coral-accent/40 bg-surface p-6 text-center"
          >
            <AlertCircle className="mx-auto h-7 w-7 text-coral-accent" aria-hidden="true" />
            <h1 className="text-base font-semibold text-ink">
              {isNotFound ? "Project not found" : "Failed to load project"}
            </h1>
            <p className="text-xs text-ink-muted">{errorMessage}</p>
            <div className="flex items-center justify-center gap-2 pt-1">
              <button
                type="button"
                onClick={() => void projectQuery.refetch()}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-elevated px-3 py-1.5 text-xs font-medium text-ink hover:border-sky-accent"
              >
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Retry</span>
              </button>
              <Link
                to="/"
                className="inline-flex items-center gap-1.5 rounded-md bg-sky-accent px-3 py-1.5 text-xs font-semibold text-canvas hover:bg-sky-accent/90"
              >
                <span>Back to projects</span>
              </Link>
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink lg:h-screen lg:overflow-hidden">
      <AppHeader
        user={user}
        onLogout={user ? () => void handleLogout() : undefined}
        sectionLabel={
          projectQuery.data ? undefined : `Project: ${projectId}`
        }
        rightSlot={
          <div className="flex flex-wrap items-center gap-1.5">
            <input
              type="text"
              aria-label="Project title"
              value={title}
              onChange={(e) => setTitle(e.currentTarget.value)}
              placeholder="Trip title"
              className="w-28 sm:w-40 rounded border border-border bg-elevated px-2 py-1 text-xs font-medium text-ink focus:border-sky-accent focus:outline-none"
            />

            <div className="flex items-center rounded border border-border bg-elevated p-0.5">
              <button
                type="button"
                aria-label="Undo"
                title="Undo (Ctrl/Cmd+Z)"
                disabled={!canUndo}
                onClick={undo}
                className="rounded p-1 text-ink-muted hover:text-ink disabled:opacity-35"
              >
                <Undo2 className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <button
                type="button"
                aria-label="Redo"
                title="Redo (Ctrl/Cmd+Shift+Z)"
                disabled={!canRedo}
                onClick={redo}
                className="rounded p-1 text-ink-muted hover:text-ink disabled:opacity-35"
              >
                <Redo2 className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>

            <button
              type="button"
              onClick={() => {
                if (conflictError) {
                  void handleForceOverwrite();
                } else {
                  void flushSave();
                }
              }}
              disabled={(!hasUnsavedChanges && !conflictError) || isSaving}
              className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-[11px] transition-colors disabled:opacity-70 ${
                conflictError
                  ? "border-amber-accent/60 bg-amber-accent/15 text-amber-accent"
                  : "border-border bg-elevated text-ink-muted hover:text-ink"
              }`}
            >
              {isSaving ? (
                <Loader2 className="h-3 w-3 animate-spin text-sky-accent" aria-hidden="true" />
              ) : (
                <Save className="h-3 w-3" aria-hidden="true" />
              )}
              <span className="tabular-telemetry">
                {conflictError
                  ? "Retry"
                  : isSaving
                    ? "Saving…"
                    : hasUnsavedChanges
                      ? "Unsaved"
                      : `Saved rev ${revision}`}
              </span>
            </button>

            <SharePopover
              projectId={projectId}
              shareEnabled={shareEnabled}
              shareSlug={shareSlug}
              onShareChanged={setShareState}
            />

            <button
              type="button"
              aria-label="Activity log"
              title="Project activity log"
              onClick={() => setAuditDrawerOpen(true)}
              className="inline-flex items-center gap-1 rounded-md border border-border bg-elevated px-2 py-1 text-xs font-medium text-ink hover:border-sky-accent/50"
            >
              <Activity className="h-3.5 w-3.5 text-sky-accent" aria-hidden="true" />
              <span className="hidden xl:inline">Log</span>
            </button>

            <button
              type="button"
              aria-pressed={previewWatermark}
              title="Toggle 5s preview clip & watermark overlay in the stage canvas"
              onClick={() => {
                setPreviewWatermark(!previewWatermark);
                setInspectorSection("export");
              }}
              className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors ${
                previewWatermark
                  ? "border-amber-accent/60 bg-amber-accent/15 text-amber-accent"
                  : "border-border bg-elevated text-ink hover:border-sky-accent/50"
              }`}
            >
              <Film className="h-3.5 w-3.5 text-teal-accent" aria-hidden="true" />
              <span className="hidden lg:inline">5s Clip Mode</span>
            </button>

            <button
              type="button"
              onClick={() => setInspectorSection("export")}
              className="inline-flex items-center gap-1.5 rounded-md bg-sky-accent px-2.5 py-1 text-xs font-medium text-canvas hover:bg-sky-accent/90 transition-colors"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Export</span>
            </button>
          </div>
        }
      />

      {conflictError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-accent/40 bg-amber-accent/15 px-4 py-2 text-xs text-ink"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-accent" aria-hidden="true" />
            <span>{conflictError}</span>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleReloadServerVersion()}
              className="inline-flex items-center gap-1 rounded border border-border bg-surface px-2.5 py-1 text-[11px] font-medium hover:border-sky-accent"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" />
              <span>Reload server version</span>
            </button>
            <button
              type="button"
              onClick={() => void handleForceOverwrite()}
              className="rounded bg-amber-accent px-2.5 py-1 text-[11px] font-semibold text-canvas"
            >
              Overwrite with my edits
            </button>
          </div>
        </div>
      ) : null}

      <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-12">
        <StageSidebar
          projectId={projectId}
          stages={stages}
          spec={spec}
          selectedStageId={selectedStageId}
          stravaConnected={stravaConnected}
          photos={projectPhotos}
          matchedPhotos={matchedPhotos}
          googlePhotosConfigured={Boolean(publicConfigQuery.data?.google_photos_configured)}
          activeTab={sidebarTab}
          pinModePhotoId={pinModePhotoId}
          onTabChange={setSidebarTab}
          onTogglePinMode={setPinModePhotoId}
          onSelectStage={selectStage}
          onStagesMutated={refreshProjectAndTelemetry}
          onPhotosMutated={refreshPhotos}
          onStageColorChange={setStageColor}
          onStageTransitionChange={setStageTransition}
          onStageCameraOverrideChange={setStageCameraOverride}
          suggestedUniformStageZoom={suggestedUniformStageZoom}
          onApplyUniformStageZoom={handleApplyUniformStageZoom}
          onResetStageCameraOverrides={handleResetStageCameraOverrides}
          onStageSettlementLabelModeChange={(stageId, mode) => {
            const stageModes = { ...useEditorStore.getState().spec.stage_settlement_label_modes };
            if (mode === null) delete stageModes[stageId];
            else stageModes[stageId] = mode;
            updateSpec({ stage_settlement_label_modes: stageModes });
          }}
          onUpdateSpec={updateSpec}
          onOpenStravaModal={() => {
            void sessionQuery.refetch();
            setStravaModalOpen(true);
          }}
        />

        <EditorPlaybackDock
          timelineStages={timelineStages}
          spec={spec}
          markedTrailsBuild={markedTrailsBuild}
          weather={weatherQuery.data ?? null}
          matchedPhotos={matchedPhotos}
          climbs={highlightsQuery.data?.climbs ?? EMPTY_CLIMBS}
          chartPoints={chartQuery.data?.points ?? EMPTY_CHART_POINTS}
          chartTotalDistanceM={chartQuery.data?.total_distance_m}
          kpis={kpis}
          selectedStageId={selectedStageId}
          pinModeActive={Boolean(pinModePhotoId)}
          previewWatermark={previewWatermark}
          effectiveDurationS={effectiveDurationS}
          estimatedMovieDurationS={estimatedMovieDurationS}
          geometryStatus={geometryStatus}
          projectTitle={title}
          onMapPinClick={(lngLat) => void handleMapPinClick(lngLat)}
          onCancelPinMode={handleCancelPinMode}
          onSelectStage={selectStage}
          onUpdateKeyframes={handleUpdateKeyframes}
          onTrimBrush={hasStages ? onTrimBrush : undefined}
        />

        <InspectorPanel
          projectId={projectId}
          section={inspectorSection}
          spec={spec}
          stageCount={stages.length}
          weatherStages={weatherStages}
          weatherSync={weatherSync}
          dayCount={dayCount}
          getCurrentProgress={getCurrentProgress}
          onSelectSection={setInspectorSection}
          onUpdateSpec={updateSpec}
          onUpdateHud={updateStatisticsPanel}
          onApplyDirectorPreset={handleApplyDirectorPreset}
          suggestedUniformStageZoom={suggestedUniformStageZoom}
          onApplyUniformStageZoom={handleApplyUniformStageZoom}
          onResetStageCameraOverrides={handleResetStageCameraOverrides}
          onFlushSave={flushSave}
          localExportSource={{
            stages: timelineStages,
            matchedPhotos,
            climbs: highlightsQuery.data?.climbs ?? EMPTY_CLIMBS,
            projectTitle: title,
            weather: weatherQuery.data ?? null,
            unavailableReason: localExportUnavailableReason,
          }}
          invalidSpecValues={invalidSpecValues}
          markedTrailsAvailability={markedTrailsAvailability}
        />
      </div>

      {stravaModalOpen ? (
        <StravaPickerModal
          projectId={projectId}
          units={spec.units}
          defaultDayIndex={Math.max(1, stages.length + 1)}
          existingStages={stages}
          onClose={() => setStravaModalOpen(false)}
          onImported={() => {
            void refreshProjectAndTelemetry();
          }}
        />
      ) : null}

      <AuditLogDrawer
        projectId={projectId}
        open={auditDrawerOpen}
        onClose={() => setAuditDrawerOpen(false)}
      />
    </div>
  );
}
