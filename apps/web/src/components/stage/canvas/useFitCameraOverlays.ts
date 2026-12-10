/** Blends the fit-track camera and projects climb and marker targets to screen. */
import { useMemo } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { formatElevation } from "../../../lib/geo/format";
import { projectLngLatToScreen, type ClimbCalloutTarget } from "../../../lib/geo/layout";
import { type ClimbProgressMarker, type EvaluatedTimelineState } from "../../../lib/geo/timeline";
import { type FitCameraSnapshot, type ProjectedCameraSnapshot } from "./types";
import { type CameraFrame, type EvaluatedStageFocus } from "../../../lib/geo/camera";

export interface UseFitCameraOverlaysArgs {
  spec: RenderSpecV2;
  fitCamera: FitCameraSnapshot | null;
  stageFocus: EvaluatedStageFocus;
  evaluated: EvaluatedTimelineState;
  cameraFrame: CameraFrame;
  activeClimbs: ClimbProgressMarker[];
  viewportSize: { width: number; height: number; };
  overlayScale: number;
}

export function useFitCameraOverlays({ spec, fitCamera, stageFocus, evaluated, cameraFrame, activeClimbs, viewportSize, overlayScale }: UseFitCameraOverlaysArgs) {
  const blendedFitCamera = useMemo<ProjectedCameraSnapshot | null>(() => {
    if (spec.camera_mode !== "fit-track" || !fitCamera) {
      return null;
    }
    if (
      stageFocus.focusWeight > 1e-4 &&
      stageFocus.targetZoom !== null &&
      Number.isFinite(evaluated.markerPosition[0]) &&
      Number.isFinite(evaluated.markerPosition[1]) &&
      Math.abs(evaluated.markerPosition[1]) <= 90
    ) {
      const w = stageFocus.focusWeight;
      return {
        center: [
          fitCamera.center[0] + (evaluated.markerPosition[0] - fitCamera.center[0]) * w,
          fitCamera.center[1] + (evaluated.markerPosition[1] - fitCamera.center[1]) * w,
        ],
        zoom: Math.min(18, Math.max(2, fitCamera.zoom + (stageFocus.targetZoom - fitCamera.zoom) * w)),
        pitch: cameraFrame.pitch,
        bearing: cameraFrame.bearing,
      };
    }
    return {
      center: fitCamera.center,
      zoom: fitCamera.zoom,
      pitch: fitCamera.pitch,
      bearing: fitCamera.bearing,
    };
  }, [
    spec.camera_mode,
    fitCamera,
    stageFocus.focusWeight,
    stageFocus.targetZoom,
    evaluated.markerPosition,
    cameraFrame.pitch,
    cameraFrame.bearing,
  ]);

  const fitClimbTargets = useMemo(() => {
    if (
      spec.camera_mode !== "fit-track" ||
      spec.show_climb_callouts === false ||
      !blendedFitCamera ||
      activeClimbs.length === 0
    ) {
      return undefined;
    }
    const targets: ClimbCalloutTarget[] = [];
    for (const climb of activeClimbs) {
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
        blendedFitCamera.center,
        blendedFitCamera.zoom,
        blendedFitCamera.pitch,
        blendedFitCamera.bearing,
        viewportSize.width,
        viewportSize.height,
      );
      if (scr.visible) {
        targets.push({
          id: climb.id,
          screenX: scr.x / overlayScale,
          screenY: scr.y / overlayScale,
          summitName: climb.summitName,
          elevLabel: formatElevation(climb.summitElevM, spec.units),
          category: climb.category,
        });
      }
    }
    return targets.length > 0 ? targets : undefined;
  }, [
    spec.camera_mode,
    spec.show_climb_callouts,
    spec.units,
    blendedFitCamera,
    activeClimbs,
    viewportSize.width,
    viewportSize.height,
    overlayScale,
  ]);

  const fitMarkerScreen = useMemo<{ x: number; y: number } | null>(() => {
    if (
      spec.camera_mode !== "fit-track" ||
      !blendedFitCamera ||
      !evaluated.activeStage ||
      !Number.isFinite(evaluated.markerPosition[0]) ||
      !Number.isFinite(evaluated.markerPosition[1]) ||
      Math.abs(evaluated.markerPosition[1]) > 90
    ) {
      return null;
    }
    const scr = projectLngLatToScreen(
      evaluated.markerPosition,
      blendedFitCamera.center,
      blendedFitCamera.zoom,
      blendedFitCamera.pitch,
      blendedFitCamera.bearing,
      viewportSize.width,
      viewportSize.height,
    );
    return scr.visible ? { x: scr.x / overlayScale, y: scr.y / overlayScale } : null;
  }, [
    spec.camera_mode,
    blendedFitCamera,
    evaluated.activeStage,
    evaluated.markerPosition,
    viewportSize.width,
    viewportSize.height,
    overlayScale,
  ]);

  return { fitClimbTargets, fitMarkerScreen, blendedFitCamera };
}
