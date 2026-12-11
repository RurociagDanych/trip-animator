/** Projects stops, photos, climb pins and the marker to screen coordinates for the active camera. */
import { useMemo } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { projectLngLatToScreen, type ClimbCalloutSlot, type StageLayoutSolution, type ViewportPadding } from "../../../lib/geo/layout";
import { DOM_PIN_LABEL_METRICS, resolveClimbPinLabels, truncatePinLabel, type PinLabelObstacle } from "../../../lib/geo/climb-names";
import { type MatchedPhoto } from "../../../lib/geo/photos";
import { type ClimbProgressMarker, type EvaluatedTimelineState } from "../../../lib/geo/timeline";
import { type FitCameraSnapshot, type ManualCameraState, type ProjectedCameraSnapshot, type ProjectedPhoto, type ProjectedPoint, type ProjectedStop } from "./types";
import { type CameraFrame } from "../../../lib/geo/camera";

export interface UseProjectedOverlaysArgs {
  manualCamera: ManualCameraState | null;
  boundsKey: string;
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  opticalScale: number;
  fitCamera: FitCameraSnapshot | null;
  blendedFitCamera: ProjectedCameraSnapshot | null;
  effectiveFollowCenter: [number, number];
  mapFollowZoom: number | null;
  cameraFrame: CameraFrame;
  followPadding: ViewportPadding;
  webglAvailable: boolean;
  viewportSize: { width: number; height: number; };
  reachedPhotos: MatchedPhoto[];
  reachedClimbs: ClimbProgressMarker[];
  renderedCalloutSlots: ClimbCalloutSlot[];
  climbOpacityById: Map<string, number>;
  climbFadingOutIds: Set<string>;
  overlayScale: number;
  layout: StageLayoutSolution;
}

export function useProjectedOverlays({ manualCamera, boundsKey, spec, evaluated, opticalScale, fitCamera, blendedFitCamera, effectiveFollowCenter, mapFollowZoom, cameraFrame, followPadding, webglAvailable, viewportSize, reachedPhotos, reachedClimbs, renderedCalloutSlots, climbOpacityById, climbFadingOutIds, overlayScale, layout }: UseProjectedOverlaysArgs) {
  const activeManualCamera = useMemo<ProjectedCameraSnapshot | null>(() => {
    if (!manualCamera || manualCamera.boundsKey !== boundsKey) {
      return null;
    }
    if (
      spec.camera_mode === "follow-marker" &&
      manualCamera.progressRatio !== evaluated.progressRatio
    ) {
      return null;
    }
    return { ...manualCamera.camera, opticalScale };
  }, [manualCamera, boundsKey, spec.camera_mode, evaluated.progressRatio, opticalScale]);

  const activeFitCamera = useMemo<ProjectedCameraSnapshot | null>(() => {
    if (
      spec.camera_mode !== "fit-track" ||
      !fitCamera ||
      !blendedFitCamera ||
      fitCamera.boundsKey !== boundsKey
    ) {
      return null;
    }
    return blendedFitCamera;
  }, [spec.camera_mode, fitCamera, blendedFitCamera, boundsKey]);

  const activeFollowCamera = useMemo<ProjectedCameraSnapshot | null>(() => {
    if (spec.camera_mode !== "follow-marker") {
      return null;
    }
    const center = effectiveFollowCenter;
    if (
      !Array.isArray(center) ||
      center.length < 2 ||
      !Number.isFinite(center[0]) ||
      !Number.isFinite(center[1]) ||
      Math.abs(center[1]) > 90
    ) {
      return null;
    }
    const zoom = mapFollowZoom ?? 11.5;
    if (!Number.isFinite(zoom)) {
      return null;
    }
    return {
      center,
      zoom,
      pitch: cameraFrame.pitch,
      bearing: cameraFrame.bearing,
      padding: followPadding,
      opticalScale,
    };
  }, [
    spec.camera_mode,
    effectiveFollowCenter,
    mapFollowZoom,
    cameraFrame.pitch,
    cameraFrame.bearing,
    followPadding,
    opticalScale,
  ]);

  const projectionCamera = activeManualCamera ?? activeFollowCamera ?? activeFitCamera;

  const projectedStops = useMemo<ProjectedStop[]>(() => {
    if (!webglAvailable || !projectionCamera) return [];
    const reached = evaluated.overnightStops.filter(
      (s) =>
        s.reached &&
        Number.isFinite(s.position[0]) &&
        Number.isFinite(s.position[1]) &&
        Math.abs(s.position[1]) <= 90,
    );
    if (reached.length === 0) return [];
    const result: ProjectedStop[] = [];
    for (const stop of reached) {
      const scr = projectLngLatToScreen(
        stop.position,
        projectionCamera.center,
        projectionCamera.zoom,
        projectionCamera.pitch,
        projectionCamera.bearing,
        viewportSize.width,
        viewportSize.height,
        projectionCamera.padding,
        projectionCamera.opticalScale,
      );
      if (scr.visible) {
        result.push({ stop, x: scr.x, y: scr.y });
      }
    }
    return result;
  }, [
    webglAvailable,
    projectionCamera,
    evaluated.overnightStops,
    viewportSize.width,
    viewportSize.height,
  ]);

  const projectedPhotos = useMemo<ProjectedPhoto[]>(() => {
    if (!webglAvailable || !projectionCamera || reachedPhotos.length === 0) return [];
    const result: ProjectedPhoto[] = [];
    for (const photo of reachedPhotos) {
      if (
        photo.pinPosition === null ||
        !Number.isFinite(photo.pinPosition[0]) ||
        !Number.isFinite(photo.pinPosition[1]) ||
        Math.abs(photo.pinPosition[1]) > 90
      ) {
        continue;
      }
      const scr = projectLngLatToScreen(
        photo.pinPosition,
        projectionCamera.center,
        projectionCamera.zoom,
        projectionCamera.pitch,
        projectionCamera.bearing,
        viewportSize.width,
        viewportSize.height,
        projectionCamera.padding,
        projectionCamera.opticalScale,
      );
      if (scr.visible) {
        result.push({ photo, x: scr.x, y: scr.y });
      }
    }
    return result;
  }, [
    webglAvailable,
    projectionCamera,
    reachedPhotos,
    viewportSize.width,
    viewportSize.height,
  ]);

  const projectedClimbPins = useMemo(() => {
    if (!webglAvailable || !projectionCamera || spec.show_climb_callouts === false) return [];
    const result: { climb: ClimbProgressMarker; x: number; y: number }[] = [];
    for (const climb of reachedClimbs) {
      if (
        !climb.summitName ||
        !Number.isFinite(climb.summitPosition[0]) ||
        !Number.isFinite(climb.summitPosition[1]) ||
        Math.abs(climb.summitPosition[1]) > 90
      ) {
        continue;
      }
      const scr = projectLngLatToScreen(
        climb.summitPosition,
        projectionCamera.center,
        projectionCamera.zoom,
        projectionCamera.pitch,
        projectionCamera.bearing,
        viewportSize.width,
        viewportSize.height,
        projectionCamera.padding,
        projectionCamera.opticalScale,
      );
      if (scr.visible) result.push({ climb, x: scr.x, y: scr.y });
    }
    return result;
  }, [
    webglAvailable,
    projectionCamera,
    spec.show_climb_callouts,
    reachedClimbs,
    viewportSize.width,
    viewportSize.height,
  ]);

  const climbPinLabels = useMemo(() => {
    const candidates = projectedClimbPins.map(({ climb, x, y }) => {
      const hasCallout = renderedCalloutSlots.some((slot) => slot.id === climb.id);
      const calloutOpacity = climbOpacityById.get(climb.id) ?? 1;
      const opacity = !hasCallout
        ? 1
        : climbFadingOutIds.has(climb.id)
          ? Math.min(1, Math.max(0, 1 - calloutOpacity))
          : 0;
      return {
        climb,
        opacity,
        x: x / overlayScale,
        y: y / overlayScale,
      };
    });
    const visible = candidates.filter((c) => c.opacity > 0.01);
    const obstacles: PinLabelObstacle[] = [
      ...renderedCalloutSlots.map((slot) => ({ ...slot.rect, ownerId: slot.id })),
      ...layout.huds.map((hud) => hud?.rect),
      layout.colorLegend?.rect,
      layout.photoCard?.rect,
      layout.chapterCard?.rect,
      layout.finalePoster?.rect,
      layout.watermarkRect,
    ].filter((rect): rect is PinLabelObstacle => Boolean(rect));
    const kept = resolveClimbPinLabels(
      visible.map(({ climb, x, y }) => ({
        id: climb.id,
        category: climb.category,
        x,
        y,
        label: truncatePinLabel(climb.summitName!),
      })),
      DOM_PIN_LABEL_METRICS,
      obstacles,
    );
    return visible.filter(({ climb }) => kept.has(climb.id));
  }, [
    projectedClimbPins,
    renderedCalloutSlots,
    climbOpacityById,
    climbFadingOutIds,
    overlayScale,
    layout.huds,
    layout.colorLegend,
    layout.photoCard,
    layout.chapterCard,
    layout.finalePoster,
    layout.watermarkRect,
  ]);

  const projectedMarker = useMemo<ProjectedPoint | null>(() => {
    if (
      !webglAvailable ||
      !projectionCamera ||
      !evaluated.activeStage ||
      !Number.isFinite(evaluated.markerPosition[0]) ||
      !Number.isFinite(evaluated.markerPosition[1]) ||
      Math.abs(evaluated.markerPosition[1]) > 90
    ) {
      return null;
    }
    const scr = projectLngLatToScreen(
      evaluated.markerPosition,
      projectionCamera.center,
      projectionCamera.zoom,
      projectionCamera.pitch,
      projectionCamera.bearing,
      viewportSize.width,
      viewportSize.height,
      projectionCamera.padding,
      projectionCamera.opticalScale,
    );
    return scr.visible ? { x: scr.x, y: scr.y } : null;
  }, [
    webglAvailable,
    projectionCamera,
    evaluated.activeStage,
    evaluated.markerPosition,
    viewportSize.width,
    viewportSize.height,
  ]);

  return { projectedMarker, projectedStops, climbPinLabels, projectedPhotos, projectionCamera };
}
