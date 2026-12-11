/** Derives stage focus, adaptive follow camera, optical zoom and pixel ratio. */
import { useMemo } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { computeCameraFrame, evaluateStageCameraFocus } from "../../../lib/geo/camera";
import { computeMapPixelRatio } from "../../../lib/geo/map-config";
import { computeAdaptiveFollowCamera, type EvaluatedTimelineState, type TimelineStage } from "../../../lib/geo/timeline";

export interface UseCameraZoomModelArgs {
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  viewportSize: { width: number; height: number; };
  journeyDurationS: number | undefined;
  travelDurationS: number | undefined;
  isPreview: boolean;
  renderMode: "interactive" | "deterministic";
}

export function useCameraZoomModel({ stages, spec, evaluated, viewportSize, journeyDurationS, travelDurationS, isPreview, renderMode }: UseCameraZoomModelArgs) {
  const stageFocus = useMemo(
    () => evaluateStageCameraFocus(stages, spec, evaluated.progressRatio),
    [stages, spec, evaluated.progressRatio],
  );

  const adaptiveFollow = useMemo(
    () =>
      spec.camera_mode === "follow-marker" ||
      (stageFocus.focusWeight > 0 && stageFocus.targetZoom !== null)
        ? computeAdaptiveFollowCamera(stages, spec, evaluated.progressRatio, {
            viewportWidth: viewportSize.width,
            viewportHeight: viewportSize.height,
            durationS: journeyDurationS,
            travelDurationS,
            isPreview,
            bounds: evaluated.bounds,
          })
        : null,
    [
      spec,
      stages,
      evaluated.progressRatio,
      evaluated.bounds,
      stageFocus.focusWeight,
      stageFocus.targetZoom,
      viewportSize.width,
      viewportSize.height,
      journeyDurationS,
      travelDurationS,
      isPreview,
    ],
  );

  const cameraFrame = useMemo(
    () =>
      computeCameraFrame(
        spec,
        evaluated,
        adaptiveFollow
          ? {
              courseBearingDeg: adaptiveFollow.courseBearingDeg,
              velocityMps: adaptiveFollow.velocityMps,
            }
          : undefined,
      ),
    [spec, evaluated, adaptiveFollow],
  );

  const keyframeZoomOffset = Number.isFinite(cameraFrame.zoomOffset) ? cameraFrame.zoomOffset! : 0;

  const keyframedBaseZoom = adaptiveFollow
    ? Math.min(18, Math.max(3, adaptiveFollow.baseZoom + keyframeZoomOffset))
    : null;

  const hasStageZoomOverride = stageFocus.focusWeight > 0 && stageFocus.targetZoom !== null;

  const mapFollowZoom =
    keyframedBaseZoom !== null
      ? hasStageZoomOverride
        ? Math.min(
            18,
            Math.max(
              3,
              keyframedBaseZoom +
                (stageFocus.targetZoom! - keyframedBaseZoom) * stageFocus.focusWeight,
            ),
          )
        : keyframedBaseZoom
      : null;

  const rawOpticalDeltaZ = adaptiveFollow
    ? Math.log2(Math.max(1, adaptiveFollow.opticalScale))
    : 0;

  const attenuatedOpticalDeltaZ = hasStageZoomOverride
    ? rawOpticalDeltaZ * (1 - stageFocus.focusWeight)
    : rawOpticalDeltaZ;

  const followOpticalDeltaZ =
    spec.camera_mode === "follow-marker" && mapFollowZoom !== null
      ? Math.min(attenuatedOpticalDeltaZ, Math.max(0, 18 - mapFollowZoom))
      : 0;

  const opticalScale = followOpticalDeltaZ > 1e-6 ? Math.pow(2, followOpticalDeltaZ) : 1;

  const effectiveFollowZoom =
    mapFollowZoom !== null ? Math.min(18, mapFollowZoom + followOpticalDeltaZ) : null;

  const opticalZoomEnabled =
    spec.camera_mode === "follow-marker" && spec.follow_zoom_mode === "adaptive";

  const targetMapPixelRatio = useMemo(
    () =>
      computeMapPixelRatio({
        viewportWidth: viewportSize.width,
        viewportHeight: viewportSize.height,
        renderMode,
        opticalZoomEnabled,
      }),
    [viewportSize.width, viewportSize.height, renderMode, opticalZoomEnabled],
  );

  const effectiveFollowCenter = useMemo<[number, number]>(() => {
    if (!adaptiveFollow) {
      return evaluated.markerPosition;
    }
    if (
      stageFocus.focusWeight > 0 &&
      stageFocus.targetZoom !== null &&
      Number.isFinite(evaluated.markerPosition[0]) &&
      Number.isFinite(evaluated.markerPosition[1]) &&
      Math.abs(evaluated.markerPosition[1]) <= 90
    ) {
      const w = stageFocus.focusWeight;
      return [
        adaptiveFollow.center[0] + (evaluated.markerPosition[0] - adaptiveFollow.center[0]) * w,
        adaptiveFollow.center[1] + (evaluated.markerPosition[1] - adaptiveFollow.center[1]) * w,
      ];
    }
    return adaptiveFollow.center;
  }, [adaptiveFollow, evaluated.markerPosition, stageFocus.focusWeight, stageFocus.targetZoom]);

  return { stageFocus, cameraFrame, adaptiveFollow, effectiveFollowCenter, mapFollowZoom, opticalScale, keyframeZoomOffset, targetMapPixelRatio, effectiveFollowZoom };
}
