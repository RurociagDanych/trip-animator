/** Pushes deck.gl layers and the camera into the map on every progress change. */
import { type Dispatch, type RefObject, type SetStateAction, useLayoutEffect } from "react";
import { type MapboxOverlay } from "@deck.gl/mapbox";
import type maplibregl from "maplibre-gl";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { clampFitTrackPadding, type ViewportPadding } from "../../../lib/geo/layout";
import { buildDeckOverlayProps, type ElevationCurtainData, type PhotoPinDatum } from "../../../lib/geo/map-config";
import { type MatchedPhoto } from "../../../lib/geo/photos";
import { type SettlementLabelController } from "../../../lib/geo/settlement-labels";
import { type ClimbProgressMarker, type EvaluatedTimelineState, type TimelineStage, type VisiblePathSegment } from "../../../lib/geo/timeline";
import { readLooseMapCenter } from "./maplibre-internals";
import { type FitCameraSnapshot } from "./types";
import { type CameraFrame, type EvaluatedStageFocus } from "../../../lib/geo/camera";

export interface UseMapSceneSyncArgs {
  mapRef: RefObject<maplibregl.Map | null>;
  overlayRef: RefObject<MapboxOverlay | null>;
  latestViewRef: RefObject<{ boundsKey: string; progressRatio: number; }>;
  evaluated: EvaluatedTimelineState;
  stabilizeTracks: (next: readonly VisiblePathSegment[]) => readonly VisiblePathSegment[];
  stabilizeCompletedTracks: (next: readonly VisiblePathSegment[]) => readonly VisiblePathSegment[];
  spec: RenderSpecV2;
  stabilizePhotoPins: (next: readonly PhotoPinDatum[]) => readonly PhotoPinDatum[];
  reachedPhotos: MatchedPhoto[];
  stages: readonly TimelineStage[];
  fullCurtainData: ElevationCurtainData | null;
  reachedClimbs: ClimbProgressMarker[];
  effectiveFollowCenter: [number, number];
  suppressMoveEventRef: RefObject<boolean>;
  fitCameraRef: RefObject<FitCameraSnapshot | null>;
  boundsKey: string;
  fitAppliedBoundsRef: RefObject<string | null>;
  fitFocusAppliedRef: RefObject<boolean>;
  viewportSize: { width: number; height: number; };
  fitPadding: ViewportPadding;
  cameraFrame: CameraFrame;
  keyframeZoomOffset: number;
  setFitCamera: Dispatch<SetStateAction<FitCameraSnapshot | null>>;
  stageFocus: EvaluatedStageFocus;
  mapFollowZoom: number | null;
  followPadding: ViewportPadding;
  settlementControllerRef: RefObject<SettlementLabelController | null>;
}

export function useMapSceneSync({ mapRef, overlayRef, latestViewRef, evaluated, stabilizeTracks, stabilizeCompletedTracks, spec, stabilizePhotoPins, reachedPhotos, stages, fullCurtainData, reachedClimbs, effectiveFollowCenter, suppressMoveEventRef, fitCameraRef, boundsKey, fitAppliedBoundsRef, fitFocusAppliedRef, viewportSize, fitPadding, cameraFrame, keyframeZoomOffset, setFitCamera, stageFocus, mapFollowZoom, followPadding, settlementControllerRef }: UseMapSceneSyncArgs) {
  useLayoutEffect(() => {
    const map = mapRef.current;
    const overlay = overlayRef.current;
    if (!map || !overlay) {
      return;
    }

    latestViewRef.current = {
      boundsKey,
      progressRatio: evaluated.progressRatio,
    };

    overlay.setProps(
      buildDeckOverlayProps(stabilizeTracks(evaluated.activePaths), evaluated.markerPosition, {
        completedTracks: stabilizeCompletedTracks(evaluated.completedPaths),
        trackWidthPx: spec.track_width_px,
        markerColorHex: spec.marker_color,
        stops: evaluated.overnightStops,
        photoPins: stabilizePhotoPins(
          reachedPhotos.map((p) => ({
            id: p.id,
            position: p.pinPosition!,
          })),
        ),
        colorBy: spec.color_by,
        elevationCurtain: spec.elevation_curtain,
        terrainExaggeration: spec.terrain_exaggeration,
        elevationStages: stages,
        elevationCurtainData: fullCurtainData,
        maxDistanceM:
          spec.visibility_mode === "full" ? undefined : evaluated.distanceTravelledM,
        transferArcs: evaluated.transferArcs,
        showTransferArcs: spec.show_transfer_arcs,
        climbPins: reachedClimbs,
        showClimbCallouts: spec.show_climb_callouts,
      }),
    );

    const hasValidBounds = evaluated.bounds.every(Number.isFinite);
    const targetCenter = effectiveFollowCenter;
    const hasValidMarker =
      Array.isArray(targetCenter) &&
      targetCenter.length >= 2 &&
      Number.isFinite(targetCenter[0]) &&
      Number.isFinite(targetCenter[1]) &&
      Math.abs(targetCenter[1]) <= 90;
    const hasValidRawMarker =
      Array.isArray(evaluated.markerPosition) &&
      evaluated.markerPosition.length >= 2 &&
      Number.isFinite(evaluated.markerPosition[0]) &&
      Number.isFinite(evaluated.markerPosition[1]) &&
      Math.abs(evaluated.markerPosition[1]) <= 90;

    try {
      suppressMoveEventRef.current = true;
      if (spec.camera_mode === "fit-track") {
        const zeroPadding = { top: 0, bottom: 0, left: 0, right: 0 };
        let baseFit =
          fitCameraRef.current && fitCameraRef.current.boundsKey === boundsKey
            ? fitCameraRef.current
            : null;
        if (hasValidBounds && fitAppliedBoundsRef.current !== boundsKey) {
          fitAppliedBoundsRef.current = boundsKey;
          fitFocusAppliedRef.current = false;
          const bounds: [[number, number], [number, number]] = [
            [evaluated.bounds[0], evaluated.bounds[1]],
            [evaluated.bounds[2], evaluated.bounds[3]],
          ];
          const mapEl = typeof map.getContainer === "function" ? map.getContainer() : null;
          const canvasW = Math.max(120, mapEl?.clientWidth || viewportSize.width);
          const canvasH = Math.max(120, mapEl?.clientHeight || viewportSize.height);
          const clampedFitPad = clampFitTrackPadding(fitPadding, canvasW, canvasH);

          if (typeof map.setPadding === "function") {
            map.setPadding(zeroPadding);
          }
          map.jumpTo({
            bearing: cameraFrame.bearing,
            pitch: 0,
            padding: zeroPadding,
          });

          const fitted =
            typeof map.cameraForBounds === "function"
              ? map.cameraForBounds(bounds, {
                  padding: clampedFitPad,
                  bearing: cameraFrame.bearing,
                })
              : undefined;
          let fallbackCenter: [number, number] | null = null;
          let fallbackZoom: number | null = null;
          const fittedZoom = fitted?.zoom;
          if (fitted && fitted.center && typeof fittedZoom === "number" && Number.isFinite(fittedZoom)) {
            const targetZoom =
              keyframeZoomOffset !== 0
                ? Math.min(18, Math.max(2, fittedZoom + keyframeZoomOffset))
                : fittedZoom;
            map.jumpTo({
              center: fitted.center,
              zoom: targetZoom,
              bearing: cameraFrame.bearing,
              pitch: cameraFrame.pitch,
              padding: zeroPadding,
            });
            const fc = fitted.center as { lng?: number; lat?: number } | [number, number];
            if (Array.isArray(fc) && fc.length >= 2) {
              fallbackCenter = [fc[0], fc[1]];
            } else if (fc && typeof fc === "object" && "lng" in fc && "lat" in fc) {
              fallbackCenter = [Number(fc.lng), Number(fc.lat)];
            }
            fallbackZoom = targetZoom;
          } else {
            map.fitBounds(bounds, {
              padding: 24,
              duration: 0,
              pitch: 0,
              bearing: cameraFrame.bearing,
            });
            if (cameraFrame.pitch > 0 && typeof map.setPitch === "function") {
              map.setPitch(cameraFrame.pitch);
            }
          }

          const rawCenter = readLooseMapCenter(map);
          const mapCenter: [number, number] | null = Array.isArray(rawCenter)
            ? rawCenter.length >= 2 && Number.isFinite(rawCenter[0]) && Number.isFinite(rawCenter[1])
              ? [rawCenter[0], rawCenter[1]]
              : null
            : rawCenter &&
                typeof rawCenter === "object" &&
                typeof rawCenter.lng === "number" &&
                typeof rawCenter.lat === "number" &&
                Number.isFinite(rawCenter.lng) &&
                Number.isFinite(rawCenter.lat)
              ? [rawCenter.lng, rawCenter.lat]
              : null;
          const mapZoom = typeof map.getZoom === "function" ? map.getZoom() : null;
          const mapPitch = typeof map.getPitch === "function" ? map.getPitch() : null;
          const mapBearing = typeof map.getBearing === "function" ? map.getBearing() : null;
          const resolvedCenter = mapCenter ?? fallbackCenter;
          const resolvedZoom =
            typeof mapZoom === "number" && Number.isFinite(mapZoom) ? mapZoom : fallbackZoom;
          if (resolvedCenter && resolvedZoom !== null && Number.isFinite(resolvedZoom)) {
            const nextFit: FitCameraSnapshot = {
              boundsKey,
              center: resolvedCenter,
              zoom: resolvedZoom,
              pitch:
                typeof mapPitch === "number" && Number.isFinite(mapPitch)
                  ? mapPitch
                  : cameraFrame.pitch,
              bearing:
                typeof mapBearing === "number" && Number.isFinite(mapBearing)
                  ? mapBearing
                  : cameraFrame.bearing,
            };
            fitCameraRef.current = nextFit;
            baseFit = nextFit;
            setFitCamera(nextFit);
          }
        }

        if (
          stageFocus.focusWeight > 1e-4 &&
          stageFocus.targetZoom !== null &&
          baseFit !== null &&
          hasValidRawMarker
        ) {
          const w = stageFocus.focusWeight;
          const blendedCenter: [number, number] = [
            baseFit.center[0] + (evaluated.markerPosition[0] - baseFit.center[0]) * w,
            baseFit.center[1] + (evaluated.markerPosition[1] - baseFit.center[1]) * w,
          ];
          const blendedZoom = Math.min(
            18,
            Math.max(2, baseFit.zoom + (stageFocus.targetZoom - baseFit.zoom) * w),
          );
          map.jumpTo({
            center: blendedCenter,
            zoom: blendedZoom,
            pitch: cameraFrame.pitch,
            bearing: cameraFrame.bearing,
            padding: zeroPadding,
          });
          fitFocusAppliedRef.current = true;
        } else if (fitFocusAppliedRef.current && baseFit !== null) {
          map.jumpTo({
            center: baseFit.center,
            zoom: baseFit.zoom,
            pitch: baseFit.pitch,
            bearing: baseFit.bearing,
            padding: zeroPadding,
          });
          fitFocusAppliedRef.current = false;
        }
      } else {
        fitAppliedBoundsRef.current = null;
        fitCameraRef.current = null;
        fitFocusAppliedRef.current = false;
        setFitCamera((prev) => (prev !== null ? null : prev));
        const followZoom = mapFollowZoom ?? 11.5;
        if (hasValidMarker && Number.isFinite(followZoom)) {
          map.jumpTo({
            center: targetCenter,
            zoom: followZoom,
            pitch: cameraFrame.pitch,
            bearing: cameraFrame.bearing,
            padding: followPadding,
          });
        }
      }
    } finally {
      suppressMoveEventRef.current = false;
    }

    settlementControllerRef.current?.syncViewport();
    map.triggerRepaint();
  }, [
    boundsKey,
    evaluated,
    reachedPhotos,
    reachedClimbs,
    stabilizeTracks,
    stabilizeCompletedTracks,
    stabilizePhotoPins,
    stages,
    fullCurtainData,
    effectiveFollowCenter,
    mapFollowZoom,
    stageFocus.focusWeight,
    stageFocus.targetZoom,
    keyframeZoomOffset,
    fitPadding,
    followPadding,
    spec.camera_mode,
    spec.track_width_px,
    spec.marker_color,
    spec.color_by,
    spec.elevation_curtain,
    spec.terrain_exaggeration,
    spec.visibility_mode,
    spec.show_transfer_arcs,
    spec.show_climb_callouts,
    cameraFrame.pitch,
    cameraFrame.bearing,
    viewportSize.width,
    viewportSize.height,
    fitAppliedBoundsRef,
    fitCameraRef,
    fitFocusAppliedRef,
    latestViewRef,
    mapRef,
    overlayRef,
    setFitCamera,
    settlementControllerRef,
    suppressMoveEventRef,
  ]);
}
