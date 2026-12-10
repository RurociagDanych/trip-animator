/** Solves the overlay layout for the current frame. */
import { useMemo } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { solveStageLayout, type ClimbCalloutTarget } from "../../../lib/geo/layout";
import { type ActivePhotoDisplay } from "../../../lib/geo/photos";
import { type AdaptiveFollowCameraResult, type ClimbProgressMarker, type EvaluatedTimelineState, type TimelineStage } from "../../../lib/geo/timeline";
import { type CameraFrame } from "../../../lib/geo/camera";

export interface UseStageLayoutArgs {
  frameSize: { width: number; height: number; };
  isPreview: boolean;
  spec: RenderSpecV2;
  previewWatermark: boolean;
  activePhoto: ActivePhotoDisplay | null;
  activeClimbs: ClimbProgressMarker[];
  fitClimbTargets: ClimbCalloutTarget[] | undefined;
  fitMarkerScreen: { x: number; y: number; } | null;
  adaptiveFollow: AdaptiveFollowCameraResult | null;
  effectiveFollowCenter: [number, number];
  mapFollowZoom: number | null;
  overlayScale: number;
  cameraFrame: CameraFrame;
  mapCredits: readonly string[];
  stages: readonly TimelineStage[];
  evaluated: EvaluatedTimelineState;
  hasActiveChapterCard: boolean;
  hasActiveFinalePoster: boolean;
  opticalScale: number;
  travelDurationS: number | undefined;
  webglAvailable: boolean;
}

export function useStageLayout({ frameSize, isPreview, spec, previewWatermark, activePhoto, activeClimbs, fitClimbTargets, fitMarkerScreen, adaptiveFollow, effectiveFollowCenter, mapFollowZoom, overlayScale, cameraFrame, mapCredits, stages, evaluated, hasActiveChapterCard, hasActiveFinalePoster, opticalScale, travelDurationS, webglAvailable }: UseStageLayoutArgs) {
  const layout = useMemo(
    () =>
      solveStageLayout({
        stages,
        spec,
        evaluated,
        viewportW: frameSize.width,
        viewportH: frameSize.height,
        isPreview: isPreview || spec.is_preview || previewWatermark,
        hasActivePhoto: spec.photo_card_style !== "cinematic_stop" && Boolean(activePhoto?.photo.src),
        hasActiveChapterCard,
        hasActiveFinalePoster,
        climbMarkers: activeClimbs,
        climbCalloutTargets: fitClimbTargets,
        markerScreen: fitMarkerScreen,
        followCamera:
          spec.camera_mode === "follow-marker" && adaptiveFollow
            ? {
                center: effectiveFollowCenter,
                zoom: (mapFollowZoom ?? adaptiveFollow.baseZoom) - Math.log2(overlayScale),
                pitch: cameraFrame.pitch,
                bearing: cameraFrame.bearing,
                opticalScale,
              }
            : undefined,
        travelDurationS,
        mapCredits,
      }),
    [
      mapCredits,
      stages,
      spec,
      evaluated,
      frameSize.width,
      frameSize.height,
      overlayScale,
      isPreview,
      previewWatermark,
      activePhoto,
      hasActiveChapterCard,
      hasActiveFinalePoster,
      activeClimbs,
      fitClimbTargets,
      fitMarkerScreen,
      adaptiveFollow,
      effectiveFollowCenter,
      mapFollowZoom,
      opticalScale,
      cameraFrame.pitch,
      cameraFrame.bearing,
      travelDurationS,
    ],
  );

  const renderedCalloutSlots = useMemo(
    () =>
      webglAvailable && spec.show_climb_callouts !== false
        ? layout.climbCallouts.filter((slot) => activeClimbs.some((c) => c.id === slot.id))
        : [],
    [webglAvailable, spec.show_climb_callouts, layout.climbCallouts, activeClimbs],
  );

  return { layout, renderedCalloutSlots };
}
