import { type MapboxOverlay } from "@deck.gl/mapbox";
import { type Map as MapLibreMap } from "maplibre-gl";
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import {
  type ActivityWeatherOut,
  type ClimbHighlightOut,
  type ManifestClimb,
  type RenderSpecV2,
  usesWeatherMetric,
} from "../../lib/api/types";
import {
} from "../../lib/geo/camera";
import { buildElevationProfile } from "../../lib/geo/elevation-profile";
import {
  firstDrawnStatisticsPanelIndex,
  panelDrawsElevationChart,
  scaleViewportPadding,
  creditStripRows,
} from "../../lib/geo/layout";
import {
  type MarkedTrailsStyleOverlay,
  type TerrainReliefOverlay,
  createArrayStabilizer,
  type PhotoPinDatum,
  buildElevationCurtainData,
  resolveMarkedTrailsOverlay,
  resolveTerrainReliefOverlay,
} from "../../lib/geo/map-config";
import {
  buildContourTileUrl,
  buildSharedDemTileUrl,
} from "../../lib/geo/contour-protocol";
import {
  type MarkedTrailsBuild,
  markedTrailsDataDate,
} from "../../lib/geo/marked-trails";
import {
  computeJourneyDurationS,
  type ActivePhotoDisplay,
  type MatchedPhoto,
} from "../../lib/geo/photos";
import {
  resolveSettlementLabelMode,
  type SettlementLabelController,
} from "../../lib/geo/settlement-labels";
import {
  evaluateTimeline,
  type TimelineStage,
  type VisiblePathSegment,
} from "../../lib/geo/timeline";
import { buildMapAttributionCredits } from "../../lib/geo/map-attribution";
import { MapAttribution } from "./MapAttribution";
import { MAP_CREDIT_STRIP_PX, MapCreditCaption } from "./MapCreditCaption";
import { StatisticsHud } from "./StatisticsHud";
import { isWebGlSupported } from "./canvas/map-sources";
import { syncInterleavedDeckDrawingBuffer } from "./canvas/deck-sync";
import { SvgFallbackLayer } from "./canvas/SvgFallbackLayer";
import { type CanvasGeometryStatus, type TripTotals, type FitCameraSnapshot, type ManualCameraState } from "./canvas/types";
import { FrameLayer } from "./canvas/FrameLayer";
import { useCanvasHandle } from "./canvas/useCanvasHandle";
import { useSettlementLabels } from "./canvas/useSettlementLabels";
import { useMapSceneSync } from "./canvas/useMapSceneSync";
import { useMapInstance } from "./canvas/useMapInstance";
import { useProjectedOverlays } from "./canvas/useProjectedOverlays";
import { useStageLayout } from "./canvas/useStageLayout";
import { useFitCameraOverlays } from "./canvas/useFitCameraOverlays";
import { useCameraZoomModel } from "./canvas/useCameraZoomModel";
import { useClimbCallouts } from "./canvas/useClimbCallouts";
import { useSettlementDetailZoom } from "./canvas/useSettlementDetailZoom";
import { useStageViewport } from "./canvas/useStageViewport";
import { PinModeBanner } from "./canvas/PinModeBanner";
import { ProjectedMarkersLayer } from "./canvas/ProjectedMarkersLayer";
import { GeometryStatusBanners } from "./canvas/GeometryStatusBanners";
import { ColorLegend } from "./canvas/ColorLegend";
import { PhotoStopCard } from "./canvas/PhotoStopCard";
import { ChapterCard } from "./canvas/ChapterCard";
import { FinalePoster } from "./canvas/FinalePoster";
import { CinematicPhotoStop } from "./canvas/CinematicPhotoStop";

const EMPTY_MATCHED_PHOTOS: readonly MatchedPhoto[] = [];
const EMPTY_CLIMBS: readonly (ClimbHighlightOut | ManifestClimb)[] = [];

export interface TripStageCanvasHandle {
  waitForReady: () => Promise<void>;
  waitForFrameSettle: (cameraChanged?: boolean) => Promise<void>;
  redrawForLocalExport: (signal: AbortSignal, initial?: boolean) => Promise<void>;
}

export type { CanvasGeometryStatus };

export interface TripStageCanvasProps {
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  progressRatio: number;
  durationS?: number;
  travelDurationS?: number;
  isPreview?: boolean;
  previewWatermark?: boolean;
  renderMode?: "interactive" | "deterministic";
  exactSize?: { width: number; height: number };
  jobId?: string;
  controllerRef?: RefObject<TripStageCanvasHandle | null>;
  geometryStatus?: CanvasGeometryStatus;
  matchedPhotos?: readonly MatchedPhoto[];
  activePhoto?: ActivePhotoDisplay | null;
  cinematicMapZoom?: number;
  climbs?: readonly (ClimbHighlightOut | ManifestClimb)[];
  pinModeActive?: boolean;
  onMapPinClick?: (lngLat: [number, number]) => void;
  onCancelPinMode?: () => void;
  projectTitle?: string;
  totalStats?: TripTotals;
  markedTrailsBuild?: MarkedTrailsBuild | null;
  weather?: ActivityWeatherOut | null;
}

export function TripStageCanvas({
  stages,
  spec,
  progressRatio,
  durationS,
  travelDurationS,
  isPreview = false,
  previewWatermark = false,
  renderMode = "interactive",
  exactSize,
  jobId,
  controllerRef,
  geometryStatus,
  matchedPhotos = EMPTY_MATCHED_PHOTOS,
  activePhoto = null,
  cinematicMapZoom = 0,
  climbs = EMPTY_CLIMBS,
  pinModeActive = false,
  onMapPinClick,
  onCancelPinMode,
  projectTitle,
  totalStats,
  markedTrailsBuild = null,
  weather = null,
}: TripStageCanvasProps) {
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const shellRef = useRef<HTMLDivElement | null>(null);
  const creditStripPxRef = useRef(MAP_CREDIT_STRIP_PX);
  const measureFitRef = useRef<(() => void) | null>(null);
  const { viewportSize, overlayScale, dockWidth, frameSize, containerFit, reserveCreditStrip } = useStageViewport({ spec, renderMode, exactSize, wrapperRef, shellRef, creditStripPxRef, measureFitRef });
  const mapContainerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const loadedStyleRef = useRef<string | null>(null);
  const appliedPixelRatioRef = useRef<number | null>(null);
  const mapReadyPromiseRef = useRef<Promise<void>>(Promise.resolve());
  const settlementControllerRef = useRef<SettlementLabelController | null>(null);
  const settlementLayersChangedRef = useRef(false);
  const fitAppliedBoundsRef = useRef<string | null>(null);
  const fitCameraRef = useRef<FitCameraSnapshot | null>(null);
  const fitFocusAppliedRef = useRef(false);
  const suppressMoveEventRef = useRef(false);
  const latestViewRef = useRef({ boundsKey: "", progressRatio: 0 });
  const [webglAvailable] = useState<boolean>(() => isWebGlSupported());
  const [fitCamera, setFitCamera] = useState<FitCameraSnapshot | null>(null);
  const [manualCamera, setManualCamera] = useState<ManualCameraState | null>(null);

  const isCinematicStop = spec.photo_card_style === "cinematic_stop";
  const journeyDurationS = useMemo(
    () =>
      isCinematicStop
        ? computeJourneyDurationS(spec, isPreview || spec.is_preview)
        : durationS,
    [isCinematicStop, spec, isPreview, durationS],
  );

  const weatherInUse = usesWeatherMetric(spec.statistics_panels);
  const evaluated = useMemo(
    () =>
      evaluateTimeline(stages, spec, progressRatio, {
        durationS: journeyDurationS,
        isPreview,
        weather: weatherInUse ? weather : null,
      }),
    [stages, spec, progressRatio, journeyDurationS, isPreview, weather, weatherInUse],
  );
  const uniformLabels = resolveSettlementLabelMode(spec, evaluated.activeStage?.id) === "uniform";
  const needsUniformLabels =
    spec.settlement_label_mode === "uniform" ||
    stages.some(({ id }) => spec.stage_settlement_label_modes[id] === "uniform");
  const { settlementDetailZoom } = useSettlementDetailZoom({ needsUniformLabels, stages, spec, viewportSize, journeyDurationS, travelDurationS, isPreview });

  const { activeClimbs, reachedClimbs, climbOpacityById, climbFadingOutIds } = useClimbCallouts({ climbs, stages, spec, evaluated, durationS, isPreview, isCinematicStop, matchedPhotos });
  const hasActiveChapterCard = Boolean(
    spec.show_chapter_cards && evaluated.chapterCard && evaluated.chapterCard.opacity > 0.01,
  );
  const hasActiveFinalePoster = Boolean(
    spec.show_finale_poster && evaluated.progressRatio >= 0.999 && stages.length > 0,
  );

  const { stageFocus, cameraFrame, adaptiveFollow, effectiveFollowCenter, mapFollowZoom, opticalScale, keyframeZoomOffset, targetMapPixelRatio, effectiveFollowZoom } = useCameraZoomModel({ stages, spec, evaluated, viewportSize, journeyDurationS, travelDurationS, isPreview, renderMode });
  const { fitClimbTargets, fitMarkerScreen, blendedFitCamera } = useFitCameraOverlays({ spec, fitCamera, stageFocus, evaluated, cameraFrame, activeClimbs, viewportSize, overlayScale });
  const markedTrailTypesKey = (spec.marked_trail_types ?? []).join(",");
  const markedTrailsPmtilesUrl = markedTrailsBuild?.pmtilesUrl ?? null;
  const markedTrailsOverlay = useMemo<MarkedTrailsStyleOverlay>(
    () =>
      resolveMarkedTrailsOverlay(
        markedTrailTypesKey
          ? (markedTrailTypesKey.split(",") as MarkedTrailsStyleOverlay["markedTrailTypes"])
          : [],
        markedTrailsPmtilesUrl,
      ),
    [markedTrailTypesKey, markedTrailsPmtilesUrl],
  );
  const markedTrailsOverlayRef = useRef(markedTrailsOverlay);
  const [failedMarkedTrailsUrl, setFailedMarkedTrailsUrl] = useState<string | null>(null);
  useEffect(() => {
    markedTrailsOverlayRef.current = markedTrailsOverlay;
  }, [markedTrailsOverlay]);

  const terrainReliefOverlay = useMemo<TerrainReliefOverlay>(
    () =>
      resolveTerrainReliefOverlay(
        spec.map_style,
        spec.show_hillshade,
        spec.show_contour_lines,
        spec.show_contour_lines ? buildContourTileUrl() : null,
        spec.show_contour_lines ? buildSharedDemTileUrl() : null,
      ),
    [spec.map_style, spec.show_hillshade, spec.show_contour_lines],
  );
  const terrainReliefOverlayRef = useRef(terrainReliefOverlay);
  useEffect(() => {
    terrainReliefOverlayRef.current = terrainReliefOverlay;
  }, [terrainReliefOverlay]);

  const mapCredits = useMemo(
    () =>
      buildMapAttributionCredits(
        spec.map_style,
        markedTrailsOverlay.pmtilesUrl && markedTrailsOverlay.pmtilesUrl !== failedMarkedTrailsUrl
          ? markedTrailsDataDate(markedTrailsBuild)
          : null,
        {
          showHillshade: terrainReliefOverlay.showHillshade,
          showContourLines: terrainReliefOverlay.showContourLines,
        },
      ),
    [
      spec.map_style,
      markedTrailsOverlay.pmtilesUrl,
      failedMarkedTrailsUrl,
      markedTrailsBuild,
      terrainReliefOverlay.showHillshade,
      terrainReliefOverlay.showContourLines,
    ],
  );

  const chipPanelIndex = firstDrawnStatisticsPanelIndex(spec.statistics_panels);

  const showEditorChip = renderMode === "interactive" && !isPreview && !spec.is_preview;
  const editorChipLabel = showEditorChip ? `${spec.resolution} • ${spec.map_style}` : null;
  const creditStripPx =
    MAP_CREDIT_STRIP_PX * (dockWidth === null ? 1 : creditStripRows(mapCredits, editorChipLabel, dockWidth));
  useLayoutEffect(() => {
    creditStripPxRef.current = creditStripPx;
    measureFitRef.current?.();
  }, [creditStripPx]);
  const { layout, renderedCalloutSlots } = useStageLayout({ frameSize, isPreview, spec, previewWatermark, activePhoto, activeClimbs, fitClimbTargets, fitMarkerScreen, adaptiveFollow, effectiveFollowCenter, mapFollowZoom, overlayScale, cameraFrame, mapCredits, stages, evaluated, hasActiveChapterCard, hasActiveFinalePoster, opticalScale, travelDurationS, webglAvailable });

  const fitPadding = useMemo(() => scaleViewportPadding(layout.fitPadding, overlayScale), [layout.fitPadding, overlayScale]);
  const followPadding = useMemo(
    () => scaleViewportPadding(layout.followPadding, overlayScale),
    [layout.followPadding, overlayScale],
  );

  const stabilizeTracks = useMemo(() => createArrayStabilizer<VisiblePathSegment>(), []);
  const stabilizeCompletedTracks = useMemo(() => createArrayStabilizer<VisiblePathSegment>(), []);

  const stabilizePhotoPins = useMemo(
    () =>
      createArrayStabilizer<PhotoPinDatum>(
        (a, b) => a.id === b.id && a.position[0] === b.position[0] && a.position[1] === b.position[1],
      ),
    [],
  );

  const reachedPhotos = useMemo(() => {
    if (!spec.show_photos) return [];
    return matchedPhotos.filter(
      (p) =>
        p.matchedProgress !== null &&
        p.pinPosition !== null &&
        (spec.visibility_mode === "full" || p.matchedProgress <= evaluated.progressRatio + 1e-6),
    );
  }, [spec.show_photos, spec.visibility_mode, matchedPhotos, evaluated.progressRatio]);

  const padKey = `${fitPadding.top},${fitPadding.bottom},${fitPadding.left},${fitPadding.right}`;
  const boundsKey = `${evaluated.bounds.join(",")}|${spec.camera_mode}|${spec.camera_preset}|${cameraFrame.pitch.toFixed(2)}|${cameraFrame.bearing.toFixed(2)}|${keyframeZoomOffset.toFixed(2)}|${viewportSize.width}x${viewportSize.height}|${padKey}`;

  const fullCurtainData = useMemo(
    () =>
      spec.elevation_curtain && spec.visibility_mode === "full" && stages.length > 0
        ? buildElevationCurtainData(stages, spec.terrain_exaggeration)
        : null,
    [spec.elevation_curtain, spec.visibility_mode, stages, spec.terrain_exaggeration],
  );

  const { projectedMarker, projectedStops, climbPinLabels, projectedPhotos, projectionCamera } = useProjectedOverlays({ manualCamera, boundsKey, spec, evaluated, opticalScale, fitCamera, blendedFitCamera, effectiveFollowCenter, mapFollowZoom, cameraFrame, followPadding, webglAvailable, viewportSize, reachedPhotos, reachedClimbs, renderedCalloutSlots, climbOpacityById, climbFadingOutIds, overlayScale, layout });
  useMapInstance({ spec, mapContainerRef, webglAvailable, mapReadyPromiseRef, cameraFrame, renderMode, targetMapPixelRatio, appliedPixelRatioRef, markedTrailsOverlayRef, terrainReliefOverlayRef, mapRef, overlayRef, loadedStyleRef, fitAppliedBoundsRef, suppressMoveEventRef, setManualCamera, latestViewRef, setFailedMarkedTrailsUrl, fitCameraRef, fitFocusAppliedRef, markedTrailsOverlay, terrainReliefOverlay, pinModeActive, onMapPinClick });
  useMapSceneSync({ mapRef, overlayRef, latestViewRef, evaluated, stabilizeTracks, stabilizeCompletedTracks, spec, stabilizePhotoPins, reachedPhotos, stages, fullCurtainData, reachedClimbs, effectiveFollowCenter, suppressMoveEventRef, fitCameraRef, boundsKey, fitAppliedBoundsRef, fitFocusAppliedRef, viewportSize, fitPadding, cameraFrame, keyframeZoomOffset, setFitCamera, stageFocus, mapFollowZoom, followPadding, settlementControllerRef });
  useSettlementLabels({ mapRef, needsUniformLabels, settlementControllerRef, settlementDetailZoom, settlementLayersChangedRef, stages, webglAvailable, renderMode, uniformLabels });
  useEffect(() => {
    const map = mapRef.current;
    const container = mapContainerRef.current;
    if (!map || !container) {
      return;
    }
    if (typeof ResizeObserver === "undefined") {
      map.resize();
      return;
    }
    const observer = new ResizeObserver(() => {
      map.resize();
      if (syncInterleavedDeckDrawingBuffer(map, overlayRef.current)) {
        map.triggerRepaint();
      }
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, [webglAvailable, exactSize]);

  useCanvasHandle({ matchedPhotos, controllerRef, settlementControllerRef, mapRef, overlayRef, mapReadyPromiseRef, settlementLayersChangedRef });
  const chartPanelIndex = spec.statistics_panels.findIndex(
    (panel) => panel.enabled && panel.metrics.length > 0 && panelDrawsElevationChart(panel),
  );
  const elevationProfile = useMemo(
    () => (chartPanelIndex >= 0 ? buildElevationProfile(stages, evaluated) : null),
    [chartPanelIndex, stages, evaluated],
  );

  const wrapperClass =
    renderMode === "deterministic" && exactSize
      ? "relative overflow-hidden bg-[#0b1117]"
      : "relative overflow-hidden rounded-lg border border-border bg-[#0b1117] shadow-2xl";

  const wrapperStyle =
    renderMode === "deterministic" && exactSize
      ? { width: `${exactSize.width}px`, height: `${exactSize.height}px` }
      : containerFit
        ? { width: `${containerFit.width}px`, height: `${containerFit.height}px` }
        : undefined;

  const displayedFollowZoom =
    spec.camera_mode === "follow-marker"
      ? effectiveFollowZoom
      : stageFocus.focusWeight > 1e-4 && stageFocus.targetZoom !== null && blendedFitCamera
        ? blendedFitCamera.zoom
        : null;

  const frame = (
    <div
      ref={wrapperRef}
      data-testid={renderMode === "deterministic" ? "deterministic-map-frame" : "editor-map-frame"}
      data-map-style={spec.map_style}
      data-camera-mode={spec.camera_mode}
      data-camera-preset={spec.camera_preset}
      data-visibility-mode={spec.visibility_mode}
      data-resolution={spec.resolution}
      data-follow-zoom={displayedFollowZoom !== null ? displayedFollowZoom.toFixed(3) : undefined}
      data-map-zoom={
        spec.camera_mode === "follow-marker" && mapFollowZoom !== null
          ? mapFollowZoom.toFixed(3)
          : undefined
      }
      data-optical-scale={opticalScale.toFixed(4)}
      data-hud-slot={layout.huds[0]?.slot ?? spec.statistics_panels[0]?.position}
      data-job-id={jobId}
      className={wrapperClass}
      style={wrapperStyle}
    >
      <div
        className={cinematicMapZoom > 0 ? "absolute inset-0" : "contents"}
        style={cinematicMapZoom > 0 ? {
          transform: `scale(${1 + 0.65 * cinematicMapZoom})`,
          transformOrigin: projectedMarker ? `${projectedMarker.x}px ${projectedMarker.y}px` : "center",
        } : undefined}
      >
      {webglAvailable ? (
        <div data-testid="map-optical-viewport" className="absolute inset-0 overflow-hidden">
          <div
            ref={mapContainerRef}
            data-testid="map-canvas-stage"
            className={`absolute inset-0 h-full w-full ${pinModeActive ? "cursor-crosshair" : ""}`}
            style={
              opticalScale !== 1
                ? {
                    transform: `scale(${opticalScale.toFixed(6)})`,
                    transformOrigin: "50% 50%",
                    willChange: renderMode === "interactive" ? "transform" : undefined,
                  }
                : undefined
            }
          />
        </div>
      ) : (
        <SvgFallbackLayer
          stages={stages}
          evaluated={evaluated}
          spec={spec}
          reachedPhotos={reachedPhotos}
          reachedClimbs={reachedClimbs}
          pinModeActive={pinModeActive}
          onMapPinClick={onMapPinClick}
        />
      )}

      {pinModeActive ? <PinModeBanner onCancelPinMode={onCancelPinMode} /> : null}

      {webglAvailable &&
      (projectedStops.length > 0 ||
        layout.climbCallouts.length > 0 ||
        climbPinLabels.length > 0 ||
        projectedPhotos.length > 0 ||
        (projectedMarker && evaluated.activeStage)) ? (
        <ProjectedMarkersLayer
          projectedStops={projectedStops}
          projectedPhotos={projectedPhotos}
          projectedMarker={projectedMarker}
          climbPinLabels={climbPinLabels}
          activeClimbs={activeClimbs}
          climbOpacityById={climbOpacityById}
          renderedCalloutSlots={renderedCalloutSlots}
          layout={layout}
          evaluated={evaluated}
          spec={spec}
          frameSize={frameSize}
          overlayScale={overlayScale}
          renderMode={renderMode}
        />
      ) : null}

      {geometryStatus && (geometryStatus.pendingCount > 0 || geometryStatus.errorCount > 0) ? (
        <GeometryStatusBanners geometryStatus={geometryStatus} />
      ) : null}

      <FrameLayer frame={frameSize} scale={overlayScale} testId="stage-overlay-layer" zClass="z-20">
      {spec.statistics_panels.map((panel, index) => (
        <StatisticsHud
          key={index}
          config={panel}
          showActivityChip={index === chipPanelIndex}
          units={spec.units}
          state={evaluated}
          layoutPlacement={layout.huds[index] ?? null}
          mapBearingDeg={projectionCamera?.bearing ?? cameraFrame.bearing}
          elevationProfile={index === chartPanelIndex ? elevationProfile : null}
        />
      ))}

      {spec.color_by !== "stage" &&
      evaluated.colorLegendStops &&
      evaluated.colorLegendStops.length > 0 &&
      layout.colorLegend ? (
        <ColorLegend colorLegend={layout.colorLegend} stops={evaluated.colorLegendStops} colorBy={spec.color_by} />
      ) : null}

      {spec.photo_card_style !== "cinematic_stop" && activePhoto && layout.photoCard && activePhoto.opacity > 0.01 && activePhoto.photo.src ? (
        <PhotoStopCard
          spec={spec}
          activePhoto={activePhoto}
          photoCard={layout.photoCard}
          projectedPhotos={projectedPhotos}
          overlayScale={overlayScale}
        />
      ) : null}

      {hasActiveChapterCard && evaluated.chapterCard && layout.chapterCard ? (
        <ChapterCard chapterCard={evaluated.chapterCard} placement={layout.chapterCard} units={spec.units} />
      ) : null}

      {hasActiveFinalePoster && layout.finalePoster ? (
        <FinalePoster
          placement={layout.finalePoster}
          stages={stages}
          totalStats={totalStats}
          projectTitle={projectTitle}
          units={spec.units}
        />
      ) : null}

      </FrameLayer>
      </div>
      {spec.photo_card_style === "cinematic_stop" && activePhoto && (activePhoto.opacity > 0 || activePhoto.outgoingPhoto) ? (
        <CinematicPhotoStop activePhoto={activePhoto} matchedPhotos={matchedPhotos} />
      ) : null}
      {layout.watermarkRect ? (
        <FrameLayer frame={frameSize} scale={overlayScale} zClass="z-[60]">
          <div
            data-testid="preview-watermark"
            className="pointer-events-none absolute z-[60] flex items-center justify-center whitespace-nowrap rounded border border-amber-accent/40 bg-canvas/75 text-[11px] font-semibold tracking-wider text-amber-accent backdrop-blur-sm"
            style={{
              left: `${layout.watermarkRect.x}px`,
              top: `${layout.watermarkRect.y}px`,
              width: `${layout.watermarkRect.width}px`,
              height: `${layout.watermarkRect.height}px`,
            }}
          >
            PREVIEW • TRIP ANIMATOR
          </div>
        </FrameLayer>
      ) : null}

      <FrameLayer frame={frameSize} scale={overlayScale} zClass="z-[70]">
        <MapAttribution credits={mapCredits} />
      </FrameLayer>
    </div>
  );

  if (!reserveCreditStrip) {
    return frame;
  }

  return (
    <div
      ref={shellRef}
      data-testid="stage-live-shell"
      className="flex max-w-full flex-col items-center"
    >
      {frame}
      <div
        data-testid="map-credit-strip"
        className="flex max-w-full shrink-0 flex-wrap items-start justify-center gap-x-3"
        style={{ minHeight: `${creditStripPx}px`, height: `${creditStripPx}px` }}
      >
        {showEditorChip ? (
          <div data-testid="editor-resolution-chip" className="pointer-events-none flex h-4 shrink-0 items-center gap-1.5 rounded border border-border/80 bg-canvas/80 px-2 text-[10px] leading-none text-ink-muted">
            <span className="tabular-telemetry">{spec.resolution}</span>
            <span>•</span>
            <span>{spec.map_style}</span>
          </div>
        ) : null}
        <MapCreditCaption credits={mapCredits} className="text-center" />
      </div>
    </div>
  );
}
