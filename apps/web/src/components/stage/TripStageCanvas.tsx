import { MapboxOverlay } from "@deck.gl/mapbox";
import {
  AlertTriangle,
  BedDouble,
  Camera,
  Coffee,
  Loader2,
  MapPin,
  Mountain,
  RefreshCw,
  Tent,
  TrainFront,
  Utensils,
  X,
} from "lucide-react";
import maplibregl, { type Map as MapLibreMap } from "maplibre-gl";
import { Protocol } from "pmtiles";
import {
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import {
  type ActivityWeatherOut,
  type ClimbHighlightOut,
  type ManifestClimb,
  type RenderSpecV2,
  type TransitionIcon,
  usesWeatherMetric,
} from "../../lib/api/types";
import {
  computeCameraFrame,
  evaluateStageCameraFocus,
  is3dCameraActive,
  smoothstep01,
} from "../../lib/geo/camera";
import {
  formatDateInTimeZone,
  formatDistance,
  formatElapsedTime,
  formatElevation,
  fitResolutionPreset,
  frameInteriorSize,
  parseResolutionPreset,
} from "../../lib/geo/format";
import { buildElevationProfile } from "../../lib/geo/elevation-profile";
import {
  clampFitTrackPadding,
  firstDrawnStatisticsPanelIndex,
  leaderEndpointForRect,
  panelDrawsElevationChart,
  projectLngLatToScreen,
  solveStageLayout,
  scaleViewportPadding,
  type ClimbCalloutTarget,
  type ViewportPadding,
  creditStripRows,
} from "../../lib/geo/layout";
import {
  DOM_PIN_LABEL_METRICS,
  PIN_LABEL_RISE_PX,
  type PinLabelObstacle,
  resolveClimbPinLabels,
  truncatePinLabel,
} from "../../lib/geo/climb-names";
import {
  CONTOUR_SOURCE_ID,
  HILLSHADE_SOURCE_ID,
  TERRAIN_SOURCE_ID,
  type MarkedTrailsStyleOverlay,
  type TerrainReliefOverlay,
  buildDeckOverlayProps,
  createArrayStabilizer,
  type PhotoPinDatum,
  buildElevationCurtainData,
  buildMapLibreInitOptions,
  computeMapPixelRatio,
  mapStyleKey,
  resolveMarkedTrailsOverlay,
  resolveTerrainReliefOverlay,
  buildTerrariumDemSourceSpec,
  resolveMapStyleUrl,
  sanitizeMapStyle,
} from "../../lib/geo/map-config";
import {
  CONTOUR_PROTOCOL_ID,
  buildContourTileUrl,
  buildSharedDemTileUrl,
  ensureTerrainContourProtocol,
} from "../../lib/geo/contour-protocol";
import {
  MARKED_TRAILS_PMTILES_PROTOCOL,
  type MarkedTrailsBuild,
  isMarkedTrailsSourceError,
  markedTrailsDataDate,
} from "../../lib/geo/marked-trails";
import {
  computeJourneyDurationS,
  progressRatioToTimeRatio,
  progressToJourneyTimeS,
  type ActivePhotoDisplay,
  type MatchedPhoto,
} from "../../lib/geo/photos";
import {
  createSettlementLabelController,
  pickSettlementDetailZoom,
  resolveSettlementLabelMode,
  type SettlementLabelController,
} from "../../lib/geo/settlement-labels";
import {
  computeAdaptiveFollowCamera,
  evaluateTimeline,
  mapClimbsToTimelineProgress,
  type ClimbProgressMarker,
  type EvaluatedTimelineState,
  type StopMarker,
  type TimelineStage,
  type VisiblePathSegment,
} from "../../lib/geo/timeline";
import { ActivityIcon, ActivityMarkerBadge, ActivitySvgGroup } from "../icons";
import { buildMapAttributionCredits } from "../../lib/geo/map-attribution";
import { MapAttribution } from "./MapAttribution";
import { MAP_CREDIT_STRIP_PX, MapCreditCaption } from "./MapCreditCaption";
import { StatisticsHud } from "./StatisticsHud";

const BUILDINGS_LAYER_ID = "trip-3d-buildings";
const EMPTY_MATCHED_PHOTOS: readonly MatchedPhoto[] = [];
const EMPTY_CLIMBS: readonly (ClimbHighlightOut | ManifestClimb)[] = [];
const OPTIONAL_TERRAIN_SOURCE_IDS = new Set<string>([
  TERRAIN_SOURCE_ID,
  HILLSHADE_SOURCE_ID,
  CONTOUR_SOURCE_ID,
]);

function isOptionalTerrainSourceError(event: object): boolean {
  const record = event as {
    sourceId?: unknown;
    error?: { message?: unknown; url?: unknown };
  };
  if (typeof record.sourceId === "string" && OPTIONAL_TERRAIN_SOURCE_IDS.has(record.sourceId)) {
    return true;
  }
  const url = typeof record.error?.url === "string" ? record.error.url : "";
  const message = typeof record.error?.message === "string" ? record.error.message : "";
  const combined = `${url} ${message}`;
  return (
    combined.includes("elevation-tiles-prod/terrarium") ||
    combined.includes(CONTOUR_PROTOCOL_ID)
  );
}

export interface TripStageCanvasHandle {
  waitForReady: () => Promise<void>;
  waitForFrameSettle: (cameraChanged?: boolean) => Promise<void>;
  redrawForLocalExport: (signal: AbortSignal, initial?: boolean) => Promise<void>;
}

export interface CanvasGeometryStatus {
  pendingCount: number;
  errorCount: number;
  onRetryFailed?: () => void;
}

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
  totalStats?: {
    distanceM: number;
    elevationGainM: number;
    movingSeconds: number;
    stageCount: number;
  };
  markedTrailsBuild?: MarkedTrailsBuild | null;
  weather?: ActivityWeatherOut | null;
}

let markedTrailsProtocolRegistered = false;

function ensureMarkedTrailsProtocol(): void {
  if (markedTrailsProtocolRegistered) {
    return;
  }
  maplibregl.addProtocol(MARKED_TRAILS_PMTILES_PROTOCOL, new Protocol().tile);
  markedTrailsProtocolRegistered = true;
}

function TransitionGlyph({ icon }: { icon: TransitionIcon }) {
  switch (icon) {
    case "bed":
      return <BedDouble className="h-3.5 w-3.5" aria-hidden="true" />;
    case "meal":
      return <Utensils className="h-3.5 w-3.5" aria-hidden="true" />;
    case "coffee":
      return <Coffee className="h-3.5 w-3.5" aria-hidden="true" />;
    case "tent":
      return <Tent className="h-3.5 w-3.5" aria-hidden="true" />;
    case "transport":
      return <TrainFront className="h-3.5 w-3.5" aria-hidden="true" />;
    default:
      return <MapPin className="h-3.5 w-3.5" aria-hidden="true" />;
  }
}

function isWebGlSupported(): boolean {
  if (
    typeof window === "undefined" ||
    typeof document === "undefined" ||
    (typeof WebGL2RenderingContext === "undefined" && typeof WebGLRenderingContext === "undefined")
  ) {
    return false;
  }
  try {
    const canvas = document.createElement("canvas");
    return Boolean(
      canvas.getContext("webgl2") ||
        canvas.getContext("webgl") ||
        canvas.getContext("experimental-webgl"),
    );
  } catch {
    return false;
  }
}

function awaitNextAnimationFrames(count = 2): Promise<void> {
  return new Promise((resolve) => {
    let remaining = Math.max(1, count);
    const step = () => {
      remaining -= 1;
      if (remaining <= 0) {
        resolve();
      } else {
        window.requestAnimationFrame(step);
      }
    };
    window.requestAnimationFrame(step);
  });
}

interface InterleavedDeckCanvasContextLike {
  getDrawingBufferSize?: () => [number, number];
  setDrawingBufferSize?: (width: number, height: number) => void;
}

interface InterleavedDeckLike {
  isInitialized?: boolean;
  device?: {
    canvasContext?: InterleavedDeckCanvasContextLike;
  };
  layerManager?: {
    updateLayers?: () => void;
  };
  needsRedraw?: (opts?: { clearRedrawFlags?: boolean }) => unknown;
  redraw?: (reason?: string) => unknown;
}

interface MapLibreInternalLike {
  _placementDirty?: boolean;
  style?: {
    placement?: {
      stale?: boolean;
    };
    pauseablePlacement?: {
      isDone?: () => boolean;
    };
  };
  getTerrain?: () => unknown;
  painter?: {
    terrainFacilitator?: {
      depthDirty?: boolean;
    };
  };
}

function getInterleavedDeck(
  map: MapLibreMap,
  overlay: MapboxOverlay | null,
): InterleavedDeckLike | undefined {
  return (
    (overlay as unknown as { _deck?: InterleavedDeckLike } | null)?._deck ??
    (map as unknown as { __deck?: InterleavedDeckLike }).__deck
  );
}

function isInterleavedDeckInitialized(map: MapLibreMap, overlay: MapboxOverlay | null): boolean {
  const deck = getInterleavedDeck(map, overlay);
  return !deck || deck.isInitialized !== false;
}

function syncInterleavedDeckDrawingBuffer(
  map: MapLibreMap,
  overlay: MapboxOverlay | null,
): boolean {
  try {
    const deck = getInterleavedDeck(map, overlay);
    const canvasContext = deck?.device?.canvasContext;
    const canvas = typeof map.getCanvas === "function" ? map.getCanvas() : null;
    if (
      !deck ||
      !canvasContext ||
      typeof canvasContext.setDrawingBufferSize !== "function" ||
      !canvas ||
      canvas.width <= 0 ||
      canvas.height <= 0
    ) {
      return false;
    }
    const current = canvasContext.getDrawingBufferSize?.();
    if (current && current[0] === canvas.width && current[1] === canvas.height) {
      return false;
    }
    canvasContext.setDrawingBufferSize(canvas.width, canvas.height);
    deck.redraw?.("Canvas resized");
    return true;
  } catch {
    return false;
  }
}

function syncInterleavedDeck(map: MapLibreMap, overlay: MapboxOverlay | null): boolean {
  try {
    const deck = getInterleavedDeck(map, overlay);
    if (!deck) {
      return true;
    }
    if (deck.isInitialized === false) {
      return false;
    }
    syncInterleavedDeckDrawingBuffer(map, overlay);
    deck.layerManager?.updateLayers?.();
    deck.needsRedraw?.({ clearRedrawFlags: true });
    return true;
  } catch {
    return true;
  }
}

function isMapPlacementSettled(map: MapLibreMap): boolean {
  const internal = map as unknown as MapLibreInternalLike;
  return (
    !internal._placementDirty &&
    !internal.style?.placement?.stale &&
    (internal.style?.pauseablePlacement?.isDone?.() ?? true)
  );
}

function markTerrainDepthDirty(map: MapLibreMap): void {
  try {
    const internal = map as unknown as MapLibreInternalLike;
    if (
      typeof internal.getTerrain === "function" &&
      internal.getTerrain() &&
      internal.painter?.terrainFacilitator
    ) {
      internal.painter.terrainFacilitator.depthDirty = true;
    }
  } catch {
    return;
  }
}

function waitForAbortableTimeout(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  }
  return new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
    };
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function raceWithAbort<T>(promise: Promise<T> | undefined, signal: AbortSignal): Promise<T | undefined> {
  if (!promise) {
    return Promise.resolve(undefined);
  }
  if (signal.aborted) {
    return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  }
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => {
      reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

function waitForMapEvent(
  map: MapLibreMap,
  event: "render" | "idle",
  timeoutMs: number,
  trigger?: () => void,
): Promise<boolean> {
  return new Promise<boolean>((resolve, reject) => {
    let settled = false;
    const onEvent = () => {
      if (settled) {
        return;
      }
      settled = true;
      window.clearTimeout(timeout);
      resolve(true);
    };
    const timeout = window.setTimeout(() => {
      if (settled) {
        return;
      }
      settled = true;
      map.off(event, onEvent);
      resolve(false);
    }, timeoutMs);
    map.once(event, onEvent);
    if (trigger) {
      try {
        trigger();
      } catch (error) {
        if (!settled) {
          settled = true;
          window.clearTimeout(timeout);
          map.off(event, onEvent);
        }
        reject(error);
      }
    }
  });
}

function sync3dBuildingsAndSky(
  map: MapLibreMap,
  enable3d: boolean,
  terrainExaggeration = 1.4,
): void {
  try {
    if (!map.isStyleLoaded()) {
      return;
    }
    const style = map.getStyle();
    if (!style || !style.sources) {
      return;
    }

    const wantTerrain = enable3d;
    const terrainCapable = map as unknown as {
      getSource?: (id: string) => unknown;
      addSource?: (id: string, spec: unknown) => void;
      setTerrain?: (terrain: { source: string; exaggeration?: number } | null) => void;
    };
    if (wantTerrain) {
      try {
        if (
          typeof terrainCapable.getSource === "function" &&
          typeof terrainCapable.addSource === "function" &&
          !terrainCapable.getSource(TERRAIN_SOURCE_ID)
        ) {
          terrainCapable.addSource(TERRAIN_SOURCE_ID, buildTerrariumDemSourceSpec());
        }
        if (typeof terrainCapable.setTerrain === "function") {
          terrainCapable.setTerrain({
            source: TERRAIN_SOURCE_ID,
            exaggeration: Math.min(3, Math.max(0.5, terrainExaggeration)),
          });
        }
      } catch {
      }
    } else if (typeof terrainCapable.setTerrain === "function") {
      try {
        terrainCapable.setTerrain(null);
      } catch {
      }
    }

    let buildingSourceId: string | null = null;
    if ("openmaptiles" in style.sources) {
      buildingSourceId = "openmaptiles";
    } else {
      for (const layer of style.layers ?? []) {
        const candidate = layer as { source?: string; "source-layer"?: string };
        if (candidate["source-layer"] === "building" && typeof candidate.source === "string") {
          buildingSourceId = candidate.source;
          break;
        }
      }
    }

    if (buildingSourceId) {
      if (!map.getLayer(BUILDINGS_LAYER_ID)) {
        map.addLayer({
          id: BUILDINGS_LAYER_ID,
          source: buildingSourceId,
          "source-layer": "building",
          type: "fill-extrusion",
          minzoom: 13,
          layout: {
            visibility: enable3d ? "visible" : "none",
          },
          paint: {
            "fill-extrusion-color": "#334155",
            "fill-extrusion-height": [
              "case",
              ["==", ["typeof", ["get", "render_height"]], "number"],
              ["get", "render_height"],
              ["==", ["typeof", ["get", "height"]], "number"],
              ["get", "height"],
              12,
            ],
            "fill-extrusion-base": [
              "case",
              ["==", ["typeof", ["get", "render_min_height"]], "number"],
              ["get", "render_min_height"],
              ["==", ["typeof", ["get", "min_height"]], "number"],
              ["get", "min_height"],
              0,
            ],
            "fill-extrusion-opacity": 0.55,
          },
        });
      } else {
        map.setLayoutProperty(
          BUILDINGS_LAYER_ID,
          "visibility",
          enable3d ? "visible" : "none",
        );
      }
    }

    const skyCapable = map as unknown as {
      setSky?: (sky: Record<string, unknown> | undefined) => void;
    };
    if (typeof skyCapable.setSky === "function") {
      if (enable3d) {
        skyCapable.setSky({
          "sky-color": "#0d1b2a",
          "sky-horizon-blend": 0.45,
          "horizon-color": "#1e293b",
          "horizon-fog-blend": 0.55,
          "fog-color": "#0f172a",
          "fog-ground-blend": 0.45,
        });
      } else {
        skyCapable.setSky(undefined);
      }
    }
  } catch {
  }
}

function SvgFallbackLayer({
  stages,
  evaluated,
  spec,
  reachedPhotos = [],
  reachedClimbs = [],
  pinModeActive = false,
  onMapPinClick,
}: {
  stages: readonly TimelineStage[];
  evaluated: EvaluatedTimelineState;
  spec: RenderSpecV2;
  reachedPhotos?: readonly MatchedPhoto[];
  reachedClimbs?: readonly ClimbProgressMarker[];
  pinModeActive?: boolean;
  onMapPinClick?: (lngLat: [number, number]) => void;
}) {
  const [minLon, minLat, maxLon, maxLat] = evaluated.bounds;
  const lonSpan = Math.max(maxLon - minLon, 0.001);
  const latSpan = Math.max(maxLat - minLat, 0.001);

  const project = (lon: number, lat: number): [number, number] => {
    const x = 32 + ((lon - minLon) / lonSpan) * 336;
    const y = 195 - ((lat - minLat) / latSpan) * 165;
    return [x, y];
  };

  const namedPins = reachedClimbs
    .filter((climb) => Boolean(climb.summitName))
    .map((climb) => {
      const [cx, cy] = project(climb.summitPosition[0], climb.summitPosition[1]);
      return { climb, cx, cy };
    });
  const labelledPinIds = resolveClimbPinLabels(
    namedPins.map(({ climb, cx, cy }) => ({
      id: climb.id,
      category: climb.category,
      x: cx,
      y: cy,
      label: truncatePinLabel(climb.summitName!),
    })),
  );

  const toPolyline = (coords: [number, number][]) =>
    coords
      .map((c, idx) => {
        const [x, y] = project(c[0], c[1]);
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join(" ");

  const [mx, my] = project(evaluated.markerPosition[0], evaluated.markerPosition[1]);
  const activeStage = evaluated.activeStage;
  const markerAccent = activeStage?.color ?? spec.track_color;

  function handleSvgClick(e: React.MouseEvent<SVGSVGElement>) {
    if (!pinModeActive || !onMapPinClick) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const vx = ((e.clientX - rect.left) / rect.width) * 400;
    const vy = ((e.clientY - rect.top) / rect.height) * 225;
    const lon = minLon + ((vx - 32) / 336) * lonSpan;
    const lat = minLat + ((195 - vy) / 165) * latSpan;
    onMapPinClick([lon, Math.min(89.9, Math.max(-89.9, lat))]);
  }

  return (
    <div className="absolute inset-0 bg-[#0b1117]">
      <div className="topo-grid-surface absolute inset-0" aria-hidden="true" />
      <svg
        viewBox="0 0 400 225"
        preserveAspectRatio="xMidYMid meet"
        onClick={handleSvgClick}
        className={`relative h-full w-full select-none ${pinModeActive ? "cursor-crosshair" : ""}`}
        role="img"
        aria-label="Route preview canvas"
      >
        {stages.length === 0 ? (
          <path
            d="M 68 175 C 122 145, 148 92, 206 105 C 254 116, 286 72, 332 69"
            fill="none"
            stroke="#38bdf8"
            strokeOpacity={0.22}
            strokeWidth={spec.track_width_px}
            strokeLinecap="round"
          />
        ) : null}

        {evaluated.visiblePaths.map((seg) => (
          <path
            key={seg.id}
            d={toPolyline(seg.path)}
            fill="none"
            stroke={`rgb(${seg.color[0]}, ${seg.color[1]}, ${seg.color[2]})`}
            strokeWidth={spec.track_width_px}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ))}

        {spec.show_transfer_arcs !== false &&
          (evaluated.transferArcs ?? [])
            .filter((arc) => arc.reached && arc.waypoints.length >= 2)
            .map((arc) => (
              <path
                key={arc.id}
                data-testid={`svg-transfer-arc-${arc.id}`}
                d={toPolyline(arc.waypoints)}
                fill="none"
                stroke="#f59e0b"
                strokeOpacity={0.75}
                strokeWidth={2}
                strokeDasharray="4 3"
              />
            ))}

        {evaluated.overnightStops
          .filter((s) => s.reached)
          .map((stop) => {
            const [sx, sy] = project(stop.position[0], stop.position[1]);
            return (
              <circle
                key={stop.stageId}
                cx={sx}
                cy={sy}
                r="5"
                fill="#141c24"
                stroke="#f59e0b"
                strokeWidth="2"
              />
            );
          })}

        {spec.show_climb_callouts !== false &&
          namedPins.map(({ climb, cx, cy }) => (
            <g key={climb.id} data-testid={`svg-climb-pin-${climb.id}`}>
              <circle cx={cx} cy={cy} r="5.5" fill="#f97316" stroke="#ffffff" strokeWidth="1.5" />
              {labelledPinIds.has(climb.id) ? (
                <text
                  x={cx}
                  y={cy - 8}
                  textAnchor="middle"
                  fill="#fef3c7"
                  fontSize="7"
                  fontWeight="700"
                >
                  {truncatePinLabel(climb.summitName!)}
                </text>
              ) : null}
            </g>
          ))}

        {reachedPhotos
          .filter((p) => p.pinPosition !== null)
          .map((photo) => {
            const [px, py] = project(photo.pinPosition![0], photo.pinPosition![1]);
            return (
              <circle
                key={photo.id}
                data-testid={`svg-photo-pin-${photo.id}`}
                cx={px}
                cy={py}
                r="5"
                fill="#0f172a"
                stroke="#38bdf8"
                strokeWidth="2"
              />
            );
          })}

        {stages.length > 0 && activeStage ? (
          <g
            data-testid={`svg-activity-marker-${activeStage.activityType}`}
            transform={`translate(${mx}, ${my})`}
          >
            <circle cx={0} cy={0} r={14} fill="#0d1319" stroke={markerAccent} strokeWidth={2} />
            <g
              transform="translate(-9, -9) scale(0.75)"
              fill="none"
              stroke="#eef2f6"
              strokeWidth={1.75}
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <ActivitySvgGroup
                type={activeStage.activityType}
                accentColor={markerAccent}
                duotoneOpacity={0.28}
              />
            </g>
          </g>
        ) : stages.length > 0 ? (
          <circle
            cx={mx}
            cy={my}
            r={Math.max(5, spec.track_width_px * 1.1)}
            fill={spec.marker_color}
            stroke="#0d1319"
            strokeWidth="2"
          />
        ) : null}
      </svg>
    </div>
  );
}

interface ProjectedStop {
  stop: StopMarker;
  x: number;
  y: number;
}

interface ProjectedPhoto {
  photo: MatchedPhoto;
  x: number;
  y: number;
}

interface FitCameraSnapshot {
  boundsKey: string;
  center: [number, number];
  zoom: number;
  pitch: number;
  bearing: number;
}

interface ProjectedPoint {
  x: number;
  y: number;
}

interface ProjectedCameraSnapshot {
  center: [number, number];
  zoom: number;
  pitch: number;
  bearing: number;
  padding?: ViewportPadding;
  opticalScale?: number;
}

interface ManualCameraState {
  boundsKey: string;
  progressRatio: number;
  camera: ProjectedCameraSnapshot;
}

function readMapCameraSnapshot(map: MapLibreMap): ProjectedCameraSnapshot | null {
  const rawCenter =
    typeof map.getCenter === "function"
      ? (map.getCenter() as unknown as { lng?: number; lat?: number } | [number, number] | null)
      : null;
  const center: [number, number] | null = Array.isArray(rawCenter)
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
  const zoom = typeof map.getZoom === "function" ? map.getZoom() : null;
  const pitch = typeof map.getPitch === "function" ? map.getPitch() : 0;
  const bearing = typeof map.getBearing === "function" ? map.getBearing() : 0;
  const rawPadding = typeof map.getPadding === "function" ? map.getPadding() : undefined;
  const padding: ViewportPadding | undefined =
    rawPadding &&
    typeof rawPadding === "object" &&
    Number.isFinite(rawPadding.top) &&
    Number.isFinite(rawPadding.bottom) &&
    Number.isFinite(rawPadding.left) &&
    Number.isFinite(rawPadding.right)
      ? {
          top: rawPadding.top ?? 0,
          bottom: rawPadding.bottom ?? 0,
          left: rawPadding.left ?? 0,
          right: rawPadding.right ?? 0,
        }
      : undefined;
  if (!center || typeof zoom !== "number" || !Number.isFinite(zoom)) {
    return null;
  }
  return {
    center,
    zoom,
    pitch: typeof pitch === "number" && Number.isFinite(pitch) ? pitch : 0,
    bearing: typeof bearing === "number" && Number.isFinite(bearing) ? bearing : 0,
    padding,
  };
}

async function preloadAndDecodeImages(urls: readonly string[]): Promise<void> {
  const uniqueUrls = Array.from(new Set(urls.filter((u) => u.length > 0)));
  if (
    uniqueUrls.length === 0 ||
    typeof Image === "undefined" ||
    (typeof navigator !== "undefined" && /jsdom/i.test(navigator.userAgent))
  ) {
    return;
  }
  await Promise.all(
    uniqueUrls.map(
      (src) =>
        new Promise<void>((resolve) => {
          const img = new Image();
          const timer = window.setTimeout(resolve, 3000);
          const finish = () => {
            window.clearTimeout(timer);
            resolve();
          };
          img.onload = () => {
            if (typeof img.decode === "function") {
              void img.decode().then(finish, finish);
            } else {
              finish();
            }
          };
          img.onerror = finish;
          img.src = src;
        }),
    ),
  );
}

interface FrameLayerProps {
  frame: { width: number; height: number };
  scale: number;
  zClass?: string;
  testId?: string;
  children: ReactNode;
}

function FrameLayer({ frame, scale, zClass, testId, children }: FrameLayerProps) {
  if (scale === 1) {
    return <>{children}</>;
  }
  return (
    <div
      data-testid={testId}
      className={`pointer-events-none absolute left-0 top-0 ${zClass ?? ""}`}
      style={{
        width: `${frame.width}px`,
        height: `${frame.height}px`,
        transform: `scale(${scale})`,
        transformOrigin: "top left",
      }}
    >
      {children}
    </div>
  );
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
  const [dockWidth, setDockWidth] = useState<number | null>(null);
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
  const [observedSize, setObservedSize] = useState<{ width: number; height: number } | null>(null);
  const [containerFit, setContainerFit] = useState<{ width: number; height: number } | null>(null);

  const fallbackResolution = useMemo(() => parseResolutionPreset(spec.resolution), [spec.resolution]);
  const viewportSize = useMemo(() => {
    if (renderMode === "deterministic" && exactSize) {
      return exactSize;
    }
    if (observedSize && observedSize.width > 0 && observedSize.height > 0) {
      return observedSize;
    }
    const aspect = fallbackResolution.width / Math.max(1, fallbackResolution.height);
    const width = 960;
    const height = Math.round(width / aspect);
    return { width, height };
  }, [renderMode, exactSize, observedSize, fallbackResolution]);

  const frameSize = useMemo(
    () => (renderMode === "deterministic" && exactSize ? exactSize : fallbackResolution),
    [renderMode, exactSize, fallbackResolution],
  );
  const overlayScale = viewportSize.width / Math.max(1, frameSize.width);
  const reserveCreditStrip = renderMode === "interactive";

  useLayoutEffect(() => {
    if (renderMode === "deterministic" && exactSize) {
      return;
    }
    const el = wrapperRef.current;
    if (!el || typeof ResizeObserver === "undefined") {
      return;
    }
    const measure = () => {
      const parent = (reserveCreditStrip ? shellRef.current : el)?.parentElement ?? null;
      const parentStyle = parent ? window.getComputedStyle(parent) : null;
      const available = parent && parentStyle
        ? {
            width: parent.clientWidth - (Number.parseFloat(parentStyle.paddingLeft) || 0) - (Number.parseFloat(parentStyle.paddingRight) || 0),
            height:
              parent.clientHeight -
              (Number.parseFloat(parentStyle.paddingTop) || 0) -
              (Number.parseFloat(parentStyle.paddingBottom) || 0) -
              (reserveCreditStrip ? creditStripPxRef.current : 0),
          }
        : null;
      if (available) setDockWidth(available.width);
      const fit = available ? fitResolutionPreset(spec.resolution, available) : null;
      setContainerFit((prev) =>
        fit && (!prev || prev.width !== fit.width || prev.height !== fit.height) ? fit : prev,
      );
      if (fit) {
        const frameStyle = window.getComputedStyle(el);
        const border = {
          width: (Number.parseFloat(frameStyle.borderLeftWidth) || 0) + (Number.parseFloat(frameStyle.borderRightWidth) || 0),
          height: (Number.parseFloat(frameStyle.borderTopWidth) || 0) + (Number.parseFloat(frameStyle.borderBottomWidth) || 0),
        };
        const interior = frameInteriorSize(fit, border);
        setObservedSize((prev) =>
          prev && prev.width === interior.width && prev.height === interior.height ? prev : interior,
        );
      } else if (el.clientWidth > 0 && el.clientHeight > 0) {
        const next = { width: el.clientWidth, height: el.clientHeight };
        setObservedSize((prev) =>
          prev && prev.width === next.width && prev.height === next.height ? prev : next,
        );
      }
    };
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    const dock = (reserveCreditStrip ? shellRef.current : el)?.parentElement;
    if (dock) {
      observer.observe(dock);
    }
    measureFitRef.current = measure;
    measure();
    return () => {
      measureFitRef.current = null;
      observer.disconnect();
    };
  }, [renderMode, exactSize, spec.resolution, reserveCreditStrip]);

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
  const settlementDetailZoom = useMemo(() => {
    if (!needsUniformLabels || stages.length === 0) {
      return pickSettlementDetailZoom();
    }
    if (spec.camera_mode === "follow-marker") {
      const zooms = [0.1, 0.3, 0.5, 0.7, 0.9]
        .map(
          (p) =>
            computeAdaptiveFollowCamera(stages, spec, p, {
              viewportWidth: viewportSize.width,
              viewportHeight: viewportSize.height,
              durationS: journeyDurationS,
              travelDurationS,
              isPreview,
            }).baseZoom,
        )
        .filter(Number.isFinite)
        .sort((a, b) => a - b);
      const medianZoom = zooms[Math.floor(zooms.length / 2)];
      return pickSettlementDetailZoom(medianZoom);
    }
    let minLon = Infinity;
    let maxLon = -Infinity;
    let minLat = Infinity;
    let maxLat = -Infinity;
    for (const stage of stages) {
      for (const point of stage.points) {
        if (!Number.isFinite(point.lon) || !Number.isFinite(point.lat)) continue;
        if (point.lon < minLon) minLon = point.lon;
        if (point.lon > maxLon) maxLon = point.lon;
        if (point.lat < minLat) minLat = point.lat;
        if (point.lat > maxLat) maxLat = point.lat;
      }
    }
    if (!Number.isFinite(minLon)) {
      return pickSettlementDetailZoom();
    }
    const maxSpan = Math.max(maxLon - minLon, maxLat - minLat, 0.005);
    return pickSettlementDetailZoom(Math.log2(360 / maxSpan) - 1);
  }, [
    needsUniformLabels,
    stages,
    spec,
    viewportSize.width,
    viewportSize.height,
    journeyDurationS,
    travelDurationS,
    isPreview,
  ]);

  const mappedClimbs = useMemo(
    () => mapClimbsToTimelineProgress(climbs, stages, spec, evaluated.progressRatio),
    [climbs, stages, spec, evaluated.progressRatio],
  );

  const reachedClimbs = useMemo(() => {
    if (!spec.show_climb_callouts) return [];
    return mappedClimbs.filter(
      (c) => spec.visibility_mode === "full" || c.reached,
    );
  }, [spec.show_climb_callouts, spec.visibility_mode, mappedClimbs]);

  const { activeClimbs, climbOpacityById, climbFadingOutIds } = useMemo(() => {
    const opacities = new Map<string, number>();
    const fadingOut = new Set<string>();
    if (!spec.show_climb_callouts || reachedClimbs.length === 0) {
      return {
        activeClimbs: [] as ClimbProgressMarker[],
        climbOpacityById: opacities,
        climbFadingOutIds: fadingOut,
      };
    }
    const dur = Number.isFinite(spec.climb_callout_duration_s)
      ? spec.climb_callout_duration_s
      : 4.0;
    if (dur <= 0) {
      for (const c of reachedClimbs) {
        opacities.set(c.id, 1);
      }
      return { activeClimbs: reachedClimbs, climbOpacityById: opacities, climbFadingOutIds: fadingOut };
    }

    const totalDurationS =
      typeof durationS === "number" && Number.isFinite(durationS) && durationS > 0
        ? durationS
        : spec.duration_seconds;
    const effectivePreview = isPreview || spec.is_preview;
    const toActiveTimeS = (p: number) => {
      const clampedP = Math.min(1 - 1e-6, Math.max(1e-6, Number.isFinite(p) ? p : 0));
      if (isCinematicStop) {
        return progressToJourneyTimeS(spec, stages, clampedP, effectivePreview);
      }
      return (
        progressRatioToTimeRatio(
          matchedPhotos,
          spec,
          clampedP,
          totalDurationS,
          effectivePreview,
          stages,
        ) * totalDurationS
      );
    };

    const currentTimeS = toActiveTimeS(evaluated.progressRatio);
    const fadeIn = Math.min(0.25, dur * 0.25);
    const fadeOut = Math.min(0.45, dur * 0.35);
    const visible: ClimbProgressMarker[] = [];

    for (const climb of reachedClimbs) {
      if (!climb.reached) {
        continue;
      }
      const summitTimeS = toActiveTimeS(climb.summitProgress);
      const elapsed = currentTimeS - summitTimeS;
      if (elapsed < -1e-6 || elapsed > dur) {
        continue;
      }
      const clampedElapsed = Math.max(0, elapsed);
      let opacity = 1;
      if (fadeIn > 1e-6 && clampedElapsed < fadeIn) {
        opacity = 0.25 + 0.75 * smoothstep01(clampedElapsed / fadeIn);
      } else if (fadeOut > 1e-6 && clampedElapsed > dur - fadeOut) {
        opacity = smoothstep01((dur - clampedElapsed) / fadeOut);
        fadingOut.add(climb.id);
      }
      if (opacity > 0.01) {
        visible.push(climb);
        opacities.set(climb.id, opacity);
      }
    }
    return { activeClimbs: visible, climbOpacityById: opacities, climbFadingOutIds: fadingOut };
  }, [
    spec,
    reachedClimbs,
    durationS,
    isPreview,
    isCinematicStop,
    matchedPhotos,
    stages,
    evaluated.progressRatio,
  ]);

  const hasActiveChapterCard = Boolean(
    spec.show_chapter_cards && evaluated.chapterCard && evaluated.chapterCard.opacity > 0.01,
  );
  const hasActiveFinalePoster = Boolean(
    spec.show_finale_poster && evaluated.progressRatio >= 0.999 && stages.length > 0,
  );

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

  const is3dActive = is3dCameraActive(spec);
  const terrain3dStateRef = useRef({
    is3dActive,
    terrainExaggeration: spec.terrain_exaggeration,
  });
  useLayoutEffect(() => {
    terrain3dStateRef.current = {
      is3dActive,
      terrainExaggeration: spec.terrain_exaggeration,
    };
  }, [is3dActive, spec.terrain_exaggeration]);

  useLayoutEffect(() => {
    const container = mapContainerRef.current;
    if (!container || !webglAvailable) {
      mapReadyPromiseRef.current = Promise.resolve();
      return;
    }

    let cancelled = false;
    const map = new maplibregl.Map(
      buildMapLibreInitOptions(container, spec.map_style, {
        pitch: cameraFrame.pitch,
        bearing: cameraFrame.bearing,
        interactive: renderMode === "interactive",
        deferStyle: true,
        pixelRatio: targetMapPixelRatio,
      }),
    );
    appliedPixelRatioRef.current = targetMapPixelRatio;
    if (markedTrailsOverlayRef.current.pmtilesUrl) {
      ensureMarkedTrailsProtocol();
    }
    if (terrainReliefOverlayRef.current.showContourLines) {
      ensureTerrainContourProtocol(maplibregl);
    }
    map.setStyle(resolveMapStyleUrl(spec.map_style), {
      transformStyle: (_prev, next) =>
        sanitizeMapStyle(
          next,
          spec.map_style,
          markedTrailsOverlayRef.current,
          terrainReliefOverlayRef.current,
        ),
    });
    const overlay = new MapboxOverlay({
      interleaved: true,
      layers: [],
    });
    map.addControl(overlay as unknown as maplibregl.IControl);
    mapRef.current = map;
    overlayRef.current = overlay;
    loadedStyleRef.current = mapStyleKey(
      spec.map_style,
      markedTrailsOverlayRef.current,
      terrainReliefOverlayRef.current,
    );
    fitAppliedBoundsRef.current = null;

    const handleManualMove = () => {
      if (suppressMoveEventRef.current) {
        return;
      }
      const snapshot = readMapCameraSnapshot(map);
      if (!snapshot) {
        return;
      }
      setManualCamera({
        boundsKey: latestViewRef.current.boundsKey,
        progressRatio: latestViewRef.current.progressRatio,
        camera: snapshot,
      });
    };
    map.on("move", handleManualMove);
    const handleDeckBufferSync = () => {
      if (syncInterleavedDeckDrawingBuffer(map, overlay)) {
        map.triggerRepaint();
      }
    };
    map.on("resize", handleDeckBufferSync);
    map.on("render", handleDeckBufferSync);
    map.on("error", (event) => {
      if (isMarkedTrailsSourceError(event)) {
        setFailedMarkedTrailsUrl(markedTrailsOverlayRef.current.pmtilesUrl);
      }
    });

    map.on("style.load", () => {
      const current = terrain3dStateRef.current;
      sync3dBuildingsAndSky(map, current.is3dActive, current.terrainExaggeration);
    });

    mapReadyPromiseRef.current = new Promise<void>((resolve) => {
      const done = () => {
        if (!cancelled) {
          resolve();
        }
      };
      const timer = window.setTimeout(done, 8000);
      map.once("load", () => {
        const current = terrain3dStateRef.current;
        sync3dBuildingsAndSky(map, current.is3dActive, current.terrainExaggeration);
        map.once("idle", () => {
          window.clearTimeout(timer);
          done();
        });
        window.setTimeout(() => {
          window.clearTimeout(timer);
          done();
        }, 2500);
      });
      map.on("error", (event) => {
        if (isOptionalTerrainSourceError(event)) {
          console.warn("Optional terrain/contour source error", event);
          return;
        }
        window.clearTimeout(timer);
        window.setTimeout(done, 150);
      });
    });

    return () => {
      cancelled = true;
      fitAppliedBoundsRef.current = null;
      fitCameraRef.current = null;
      fitFocusAppliedRef.current = false;
      map.off("move", handleManualMove);
      map.off("resize", handleDeckBufferSync);
      map.off("render", handleDeckBufferSync);
      try {
        map.removeControl(overlay as unknown as maplibregl.IControl);
      } catch {
      }
      overlay.finalize();
      map.remove();
      mapRef.current = null;
      overlayRef.current = null;
      appliedPixelRatioRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [webglAvailable, renderMode]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || appliedPixelRatioRef.current === targetMapPixelRatio) {
      return;
    }
    if (typeof map.setPixelRatio !== "function") {
      appliedPixelRatioRef.current = targetMapPixelRatio;
      return;
    }
    try {
      suppressMoveEventRef.current = true;
      map.setPixelRatio(targetMapPixelRatio);
      appliedPixelRatioRef.current = targetMapPixelRatio;
      syncInterleavedDeckDrawingBuffer(map, overlayRef.current);
      map.triggerRepaint();
    } finally {
      suppressMoveEventRef.current = false;
    }
  }, [targetMapPixelRatio, webglAvailable, renderMode]);

  useEffect(() => {
    const map = mapRef.current;
    const styleKey = mapStyleKey(spec.map_style, markedTrailsOverlay, terrainReliefOverlay);
    if (!map || loadedStyleRef.current === styleKey) {
      return;
    }
    loadedStyleRef.current = styleKey;
    if (markedTrailsOverlay.pmtilesUrl) {
      ensureMarkedTrailsProtocol();
    }
    if (terrainReliefOverlay.showContourLines) {
      ensureTerrainContourProtocol(maplibregl);
    }
    map.setStyle(resolveMapStyleUrl(spec.map_style), {
      diff: false,
      transformStyle: (_prev, next) =>
        sanitizeMapStyle(next, spec.map_style, markedTrailsOverlay, terrainReliefOverlay),
    });
  }, [spec.map_style, markedTrailsOverlay, terrainReliefOverlay]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) {
      return;
    }
    sync3dBuildingsAndSky(map, is3dActive, spec.terrain_exaggeration);
  }, [is3dActive, spec.terrain_exaggeration]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !pinModeActive || !onMapPinClick) {
      return;
    }
    const handleClick = (e: maplibregl.MapMouseEvent) => {
      onMapPinClick([e.lngLat.lng, e.lngLat.lat]);
    };
    map.on("click", handleClick);
    return () => {
      map.off("click", handleClick);
    };
  }, [pinModeActive, onMapPinClick, webglAvailable]);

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

          const rawCenter =
            typeof map.getCenter === "function"
              ? (map.getCenter() as unknown as { lng?: number; lat?: number } | [number, number] | null)
              : null;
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
  ]);

  useLayoutEffect(() => {
    const map = mapRef.current;
    if (!map || !needsUniformLabels) {
      settlementControllerRef.current = null;
      return;
    }
    const controller = createSettlementLabelController({
      map,
      stages,
      detailZoom: settlementDetailZoom,
      onLayersChanged: () => {
        settlementLayersChangedRef.current = true;
      },
    });
    settlementControllerRef.current = controller;
    const onStyleLoad = () => {
      controller.handleStyleLoad();
    };
    const onMoveEnd = () => {
      void controller.syncViewport();
    };
    map.on("style.load", onStyleLoad);
    map.on("moveend", onMoveEnd);
    return () => {
      map.off("style.load", onStyleLoad);
      map.off("moveend", onMoveEnd);
      if (settlementControllerRef.current === controller) {
        settlementControllerRef.current = null;
      }
      if (mapRef.current === map) {
        controller.dispose();
      }
    };
  }, [stages, webglAvailable, renderMode, needsUniformLabels, settlementDetailZoom]);

  useLayoutEffect(() => {
    settlementControllerRef.current?.setEnabled(uniformLabels);
  }, [uniformLabels, stages, webglAvailable, renderMode, needsUniformLabels, settlementDetailZoom]);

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

  const photoUrlsKey = useMemo(
    () => matchedPhotos.map((p) => p.src).filter(Boolean),
    [matchedPhotos],
  );

  useImperativeHandle(
    controllerRef,
    () => ({
      redrawForLocalExport: async (signal, initial = false) => {
        signal.throwIfAborted();
        const photosReady = initial ? preloadAndDecodeImages(photoUrlsKey) : undefined;
        await raceWithAbort(
          settlementControllerRef.current?.waitForSync(initial ? 5000 : 1200),
          signal,
        );
        signal.throwIfAborted();
        const map = mapRef.current;
        const deadline = performance.now() + (initial ? 8000 : 4000);
        while (map && mapRef.current === map) {
          signal.throwIfAborted();
          const deckReady = syncInterleavedDeck(map, overlayRef.current);
          markTerrainDepthDirty(map);
          map.redraw();
          if (
            (map.loaded() && map.areTilesLoaded() && deckReady && isMapPlacementSettled(map)) ||
            performance.now() >= deadline
          ) {
            break;
          }
          await waitForAbortableTimeout(32, signal);
        }
        await raceWithAbort(photosReady, signal);
        signal.throwIfAborted();
      },
      waitForReady: async () => {
        await Promise.all([
          mapReadyPromiseRef.current,
          settlementControllerRef.current?.waitForSync(5000),
        ]);
        const map = mapRef.current;
        if (map) {
          const deckDeadline = performance.now() + 4000;
          while (
            mapRef.current === map &&
            !isInterleavedDeckInitialized(map, overlayRef.current) &&
            performance.now() < deckDeadline
          ) {
            await new Promise<void>((resolve) => window.setTimeout(resolve, 32));
          }
        }
        await awaitNextAnimationFrames(2);
      },
      waitForFrameSettle: async (cameraChanged = true) => {
        const map = mapRef.current;
        if (!map) {
          await awaitNextAnimationFrames(1);
          return;
        }
        await settlementControllerRef.current?.waitForSync(4000);
        if (mapRef.current !== map) {
          return;
        }
        await awaitNextAnimationFrames(1);
        if (mapRef.current !== map) {
          return;
        }
        let idleObserved = false;
        const onIdleBeforeRender = () => {
          idleObserved = true;
        };
        let deckReady = true;
        map.on("idle", onIdleBeforeRender);
        try {
          await waitForMapEvent(map, "render", 1200, () => {
            deckReady = syncInterleavedDeck(map, overlayRef.current);
            markTerrainDepthDirty(map);
            map.triggerRepaint();
          });
        } finally {
          map.off("idle", onIdleBeforeRender);
        }
        if (mapRef.current !== map) {
          return;
        }
        const settlementChanged = settlementLayersChangedRef.current;
        settlementLayersChangedRef.current = false;
        const mapLoaded = typeof map.loaded === "function" ? map.loaded() : true;
        const areTilesLoaded =
          typeof map.areTilesLoaded === "function" ? map.areTilesLoaded() : true;
        const tilesCached = mapLoaded && areTilesLoaded;
        const placementSettled = isMapPlacementSettled(map);
        if (deckReady && tilesCached && placementSettled) {
          return;
        }
        if (idleObserved && deckReady && mapLoaded && placementSettled) {
          return;
        }
        const settleTimeoutMs =
          cameraChanged || settlementChanged || !deckReady || !placementSettled ? 4000 : 1200;
        if (!idleObserved) {
          await waitForMapEvent(map, "idle", settleTimeoutMs);
          if (mapRef.current !== map) {
            return;
          }
        }
        if (!isInterleavedDeckInitialized(map, overlayRef.current)) {
          const deckDeadline = performance.now() + 4000;
          while (
            mapRef.current === map &&
            !isInterleavedDeckInitialized(map, overlayRef.current) &&
            performance.now() < deckDeadline
          ) {
            await new Promise<void>((resolve) => window.setTimeout(resolve, 32));
          }
          if (mapRef.current !== map) {
            return;
          }
        }
        await waitForMapEvent(map, "render", 1200, () => {
          syncInterleavedDeck(map, overlayRef.current);
          markTerrainDepthDirty(map);
          map.triggerRepaint();
        });
      },
    }),
    [photoUrlsKey],
  );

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

      {pinModeActive ? (
        <div
          data-testid="pin-mode-banner"
          className="absolute top-3 left-1/2 z-40 flex -translate-x-1/2 items-center gap-2 rounded-full border border-amber-accent bg-canvas/95 px-3.5 py-1.5 text-xs font-medium text-ink shadow-xl backdrop-blur-md"
        >
          <MapPin className="h-3.5 w-3.5 text-amber-accent" aria-hidden="true" />
          <span>Click anywhere on the map or route to snap photo pin</span>
          {onCancelPinMode ? (
            <button
              type="button"
              onClick={onCancelPinMode}
              aria-label="Cancel pin mode"
              className="rounded-full p-0.5 text-ink-muted hover:bg-elevated hover:text-ink"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          ) : null}
        </div>
      ) : null}

      {webglAvailable &&
      (projectedStops.length > 0 ||
        layout.climbCallouts.length > 0 ||
        climbPinLabels.length > 0 ||
        projectedPhotos.length > 0 ||
        (projectedMarker && evaluated.activeStage)) ? (
        <div className="pointer-events-none absolute inset-0 z-10 overflow-hidden">
          {projectedStops.map(({ stop, x, y }) => (
            <div
              key={stop.stageId}
              data-testid={`stop-marker-${stop.stageId}`}
              className="absolute flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-amber-accent bg-canvas/90 text-amber-accent shadow-md"
              style={{ left: `${x}px`, top: `${y}px` }}
              title={`Day ${stop.dayIndex}: ${stop.name}`}
            >
              <TransitionGlyph icon={stop.transition} />
            </div>
          ))}

          {spec.show_climb_callouts !== false && layout.climbCallouts.length > 0
            ? (() => {
                const climbById = new Map(activeClimbs.map((c) => [c.id, c]));
                const renderedSlots = renderedCalloutSlots;
                if (renderedSlots.length === 0) return null;
                return (
                  <FrameLayer frame={frameSize} scale={overlayScale} testId="climb-overlay-layer">
                    <svg
                      data-testid="climb-callout-leaders"
                      viewBox={`0 0 ${frameSize.width} ${frameSize.height}`}
                      className="pointer-events-none absolute inset-0 h-full w-full"
                      aria-hidden="true"
                    >
                      {renderedSlots.map((slot) => {
                        const [edgeX, edgeY] = leaderEndpointForRect(
                          slot.rect,
                          slot.anchorX,
                          slot.anchorY,
                        );
                        const opacity = Number((climbOpacityById.get(slot.id) ?? 1).toFixed(3));
                        const leaderStrokeWidth = Number(
                          Math.max(1.25, Math.min(2.5, 1.5 * Math.sqrt(slot.scale))).toFixed(2),
                        );
                        const anchorRadius = Number(
                          Math.max(2.75, Math.min(5, 3.5 * Math.sqrt(slot.scale))).toFixed(2),
                        );
                        return (
                          <g
                            key={slot.id}
                            data-testid={`climb-leader-group-${slot.id}`}
                            style={{ opacity }}
                          >
                            <line
                              x1={slot.anchorX}
                              y1={slot.anchorY}
                              x2={edgeX}
                              y2={edgeY}
                              stroke="rgba(13, 19, 25, 0.72)"
                              strokeWidth={leaderStrokeWidth + 1.5}
                              strokeLinecap="round"
                            />
                            <line
                              data-testid={`climb-leader-${slot.id}`}
                              x1={slot.anchorX}
                              y1={slot.anchorY}
                              x2={edgeX}
                              y2={edgeY}
                              stroke="rgba(251, 146, 60, 0.92)"
                              strokeWidth={leaderStrokeWidth}
                              strokeLinecap="round"
                            />
                            <circle
                              cx={slot.anchorX}
                              cy={slot.anchorY}
                              r={anchorRadius + 1.25}
                              fill="none"
                              stroke="rgba(13, 19, 25, 0.72)"
                              strokeWidth={1.25}
                            />
                            <circle
                              data-testid={`climb-anchor-${slot.id}`}
                              cx={slot.anchorX}
                              cy={slot.anchorY}
                              r={anchorRadius}
                              fill="#f97316"
                              stroke="#ffffff"
                              strokeWidth={1.5}
                            />
                          </g>
                        );
                      })}
                    </svg>
                    {renderedSlots.map((slot) => {
                      const climb = climbById.get(slot.id)!;
                      const opacity = climbOpacityById.get(slot.id) ?? 1;
                      const s = slot.scale;
                      const fontSizePx = Math.max(7, Math.round(9 * s * 10) / 10);
                      const iconSizePx = Math.max(8, Math.round(10 * s));
                      const gapPx = Math.max(2, Math.round(4 * s));
                      const padXPx = Math.max(4, Math.round(6 * s));
                      const padYPx = Math.max(2, Math.round(2 * s));
                      const radiusPx = Math.max(3, Math.round(4 * s));
                      return (
                        <div
                          key={slot.id}
                          data-testid={`climb-callout-${slot.id}`}
                          data-callout-scale={s.toFixed(2)}
                          className="absolute flex items-center"
                          style={{
                            left: `${slot.rect.x}px`,
                            top: `${slot.rect.y}px`,
                            width: `${slot.rect.width}px`,
                            height: `${slot.rect.height}px`,
                            opacity: Number(opacity.toFixed(3)),
                          }}
                        >
                          <div
                            className="inline-flex h-full w-full items-center overflow-hidden border border-orange-400/60 bg-canvas/92 font-semibold text-ink shadow-md backdrop-blur-sm"
                            style={{
                              fontSize: `${fontSizePx}px`,
                              lineHeight: 1.2,
                              gap: `${gapPx}px`,
                              paddingInline: `${padXPx}px`,
                              paddingBlock: `${padYPx}px`,
                              borderRadius: `${radiusPx}px`,
                            }}
                          >
                            <Mountain
                              className="shrink-0 text-orange-400"
                              style={{ width: `${iconSizePx}px`, height: `${iconSizePx}px` }}
                              aria-hidden="true"
                            />
                            <span className="min-w-0 flex-1 truncate">{climb.summitName}</span>
                            <span className="tabular-telemetry shrink-0 text-ink-muted">
                              {formatElevation(climb.summitElevM, spec.units)}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </FrameLayer>
                );
              })()
            : null}

          {climbPinLabels.length > 0 ? (
            <FrameLayer frame={frameSize} scale={overlayScale} testId="climb-pin-label-layer">
              {climbPinLabels.map(({ climb, x, y, opacity }) => (
                <div
                  key={climb.id}
                  data-testid={`climb-pin-label-${climb.id}`}
                  className="absolute -translate-x-1/2 whitespace-nowrap text-[10px] font-bold leading-3 text-amber-100 [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]"
                  style={{
                    left: `${x}px`,
                    top: `${y - PIN_LABEL_RISE_PX}px`,
                    opacity: Number(opacity.toFixed(3)),
                  }}
                >
                  {truncatePinLabel(climb.summitName!)}
                </div>
              ))}
            </FrameLayer>
          ) : null}

          {projectedPhotos.map(({ photo, x, y }) => (
            <div
              key={photo.id}
              data-testid={`photo-pin-${photo.id}`}
              className="absolute flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-sky-accent bg-canvas/90 text-sky-accent shadow-md"
              style={{ left: `${x}px`, top: `${y}px` }}
              title={photo.caption ?? "Photo stop"}
            >
              <Camera className="h-3 w-3" aria-hidden="true" />
            </div>
          ))}

          {projectedMarker && evaluated.activeStage ? (
            <div
              className="absolute -translate-x-1/2 -translate-y-1/2"
              style={{ left: `${projectedMarker.x}px`, top: `${projectedMarker.y}px` }}
            >
              <ActivityMarkerBadge
                type={evaluated.activeStage.activityType}
                colorHex={evaluated.activeStage.color || spec.track_color}
                sizePx={renderMode === "deterministic" ? 32 : 28}
                pulse={renderMode === "interactive"}
                title={evaluated.activeStage.name}
              />
            </div>
          ) : null}
        </div>
      ) : null}

      {geometryStatus && (geometryStatus.pendingCount > 0 || geometryStatus.errorCount > 0) ? (
        <div className="absolute top-3 left-3 z-30 flex flex-col gap-1.5">
          {geometryStatus.pendingCount > 0 ? (
            <div
              data-testid="geometry-loading-pill"
              className="inline-flex items-center gap-1.5 rounded-md border border-sky-accent/40 bg-canvas/85 px-2.5 py-1 text-[11px] font-medium text-ink shadow-md backdrop-blur-sm"
            >
              <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-accent" aria-hidden="true" />
              <span>
                Loading {geometryStatus.pendingCount} stage{geometryStatus.pendingCount > 1 ? "s" : ""}…
              </span>
            </div>
          ) : null}

          {geometryStatus.errorCount > 0 ? (
            <div
              role="alert"
              data-testid="geometry-error-banner"
              className="inline-flex items-center gap-2 rounded-md border border-coral-accent/50 bg-canvas/90 px-2.5 py-1.5 text-[11px] text-ink shadow-md backdrop-blur-sm"
            >
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-coral-accent" aria-hidden="true" />
              <span>
                {geometryStatus.errorCount} stage geometry failed to load.
              </span>
              {geometryStatus.onRetryFailed ? (
                <button
                  type="button"
                  onClick={geometryStatus.onRetryFailed}
                  className="inline-flex items-center gap-1 rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] font-semibold text-sky-accent hover:border-sky-accent"
                >
                  <RefreshCw className="h-3 w-3" aria-hidden="true" />
                  <span>Retry</span>
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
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
        <div
          data-testid="color-by-legend"
          className="pointer-events-none absolute z-20 flex flex-wrap items-center gap-1.5 rounded-md border border-white/15 bg-canvas/85 px-2.5 py-1 text-[10px] text-ink shadow-md backdrop-blur-md"
          style={{
            left: `${layout.colorLegend.rect.x}px`,
            top: `${layout.colorLegend.rect.y}px`,
            maxWidth: `${layout.colorLegend.rect.width}px`,
          }}
        >
          <span className="font-semibold uppercase tracking-wide text-ink-muted">
            {spec.color_by}
          </span>
          <div className="flex flex-wrap items-center gap-1">
            {evaluated.colorLegendStops.map((stop, idx) => (
              <span key={`${stop.label}-${idx}`} className="inline-flex items-center gap-1">
                <span
                  className="h-2 w-2 rounded-full"
                  style={{ backgroundColor: stop.color }}
                  aria-hidden="true"
                />
                <span className="tabular-telemetry text-[9px] text-ink-muted">{stop.label}</span>
              </span>
            ))}
          </div>
        </div>
      ) : null}

      {spec.photo_card_style !== "cinematic_stop" && activePhoto && layout.photoCard && activePhoto.opacity > 0.01 && activePhoto.photo.src ? (() => {
        const cardStyle = spec.photo_card_style ?? "corner";
        const cardRect = layout.photoCard.rect;
        const cardScale = layout.photoCard.scale;
        const baseW = cardRect.width / cardScale;
        const baseH = cardRect.height / cardScale;
        const left = cardRect.x + (cardRect.width - baseW) / 2;
        const top = cardRect.y + (cardRect.height - baseH) / 2;
        const activePinProj = projectedPhotos.find((p) => p.photo.id === activePhoto.photo.id);
        const cardCenterX = cardRect.x + cardRect.width / 2;
        const cardCenterY = cardRect.y + cardRect.height / 2;
        const imgScale =
          cardStyle === "cinematic" ? activePhoto.kenBurnsScale : 1;

        return (
          <>
            {cardStyle === "polaroid" && activePinProj ? (
              <svg
                className="pointer-events-none absolute inset-0 z-10 h-full w-full"
                aria-hidden="true"
              >
                <line
                  data-testid="photo-leader"
                  x1={activePinProj.x / overlayScale}
                  y1={activePinProj.y / overlayScale}
                  x2={cardCenterX}
                  y2={cardCenterY}
                  stroke="rgba(248, 250, 252, 0.85)"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                />
              </svg>
            ) : null}
            <figure
              data-testid="photo-stop-card"
              data-photo-id={activePhoto.photo.id}
              data-photo-corner={layout.photoCard.corner}
              data-photo-style={cardStyle}
              data-photo-position={spec.photo_card_position}
              data-photo-scale={cardScale}
              className={`pointer-events-none absolute z-20 flex flex-col overflow-hidden shadow-2xl ${
                cardStyle === "polaroid"
                  ? "rounded-sm border border-slate-200 bg-[#f8fafc] p-2 pb-3 text-slate-900"
                  : cardStyle === "cinematic"
                    ? "rounded-xl border border-white/25 bg-black/95 text-ink"
                    : "rounded-lg border border-white/20 bg-canvas/90 text-ink backdrop-blur-md"
              }`}
              style={{
                left: `${left}px`,
                top: `${top}px`,
                width: `${baseW}px`,
                height: `${baseH}px`,
                opacity: activePhoto.opacity,
                transform: `scale(${cardScale * activePhoto.scale})${cardStyle === "polaroid" ? " rotate(-1.5deg)" : ""}`,
                transformOrigin: "center center",
              }}
            >
              <div className="min-h-0 flex-1 overflow-hidden">
                <img
                  src={activePhoto.photo.src}
                  alt={activePhoto.photo.caption ?? "Trip photo stop"}
                  className="h-full w-full object-cover"
                  style={{
                    transform: imgScale !== 1 ? `scale(${imgScale.toFixed(4)})` : undefined,
                    transformOrigin: "center center",
                  }}
                />
              </div>
              <figcaption
                className={`flex shrink-0 flex-col gap-0.5 px-2.5 py-1.5 text-[10px] leading-snug ${
                  cardStyle === "polaroid" ? "text-slate-900" : "text-ink"
                }`}
              >
                <span className="line-clamp-2 font-medium break-words">
                  {activePhoto.photo.caption || "Photo stop"}
                </span>
                {activePhoto.photo.takenAtUtc ? (
                  <span
                    className={`tabular-telemetry text-[9px] ${
                      cardStyle === "polaroid" ? "text-slate-500" : "text-ink-muted"
                    }`}
                  >
                    {formatDateInTimeZone(activePhoto.photo.takenAtUtc, spec.statistics_panels[0]?.time_zone ?? "UTC")}
                  </span>
                ) : null}
              </figcaption>
            </figure>
          </>
        );
      })() : null}

      {hasActiveChapterCard && evaluated.chapterCard && layout.chapterCard ? (
        <div
          data-testid="chapter-card"
          className="pointer-events-none absolute z-20 rounded-lg border border-white/20 bg-canvas/90 px-3.5 py-2.5 shadow-2xl backdrop-blur-md"
          style={{
            left: `${layout.chapterCard.rect.x}px`,
            top: `${layout.chapterCard.rect.y}px`,
            width: `${layout.chapterCard.rect.width / layout.chapterCard.scale}px`,
            transform: layout.chapterCard.scale === 1 ? undefined : `scale(${layout.chapterCard.scale})`,
            transformOrigin: layout.chapterCard.scale === 1 ? undefined : "top left",
            opacity: evaluated.chapterCard.opacity,
          }}
        >
          <div className="flex items-center justify-between gap-2 text-[10px] font-semibold uppercase tracking-wider text-amber-accent">
            <span className="inline-flex items-center gap-1.5">
              <ActivityIcon
                type={evaluated.chapterCard.activityType}
                size={13}
                accentColor="#f59e0b"
              />
              <span>Day {evaluated.chapterCard.dayIndex}</span>
            </span>
            <span className="tabular-telemetry text-ink-muted">
              {formatDistance(evaluated.chapterCard.distanceM, spec.units)} • +
              {formatElevation(evaluated.chapterCard.elevationGainM, spec.units)}
            </span>
          </div>
          <div className="mt-1 truncate text-sm font-semibold text-ink">
            {evaluated.chapterCard.title}
          </div>
        </div>
      ) : null}

      {hasActiveFinalePoster && layout.finalePoster ? (() => {
        const summaryDistance =
          totalStats?.distanceM ??
          stages.reduce((acc, s) => acc + s.distanceM, 0);
        const summaryElev =
          totalStats?.elevationGainM ??
          stages.reduce((acc, s) => acc + s.elevationGainM, 0);
        const summaryMoving =
          totalStats?.movingSeconds ??
          stages.reduce((acc, s) => acc + s.movingSeconds, 0);
        const summaryStages = totalStats?.stageCount ?? stages.length;

        return (
          <div
            data-testid="finale-poster-card"
            className="pointer-events-none absolute z-30 flex flex-col justify-between rounded-xl border border-white/25 bg-canvas/92 p-4 shadow-2xl backdrop-blur-md"
            style={{
              left: `${layout.finalePoster.rect.x}px`,
              top: `${layout.finalePoster.rect.y}px`,
              width: `${layout.finalePoster.rect.width}px`,
              minHeight: `${layout.finalePoster.rect.height}px`,
            }}
          >
            <div>
              <div className="text-[10px] font-semibold uppercase tracking-widest text-amber-accent">
                Expedition Complete
              </div>
              <h2 className="mt-1 truncate text-base font-bold text-ink">
                {projectTitle || "Trip Summary"}
              </h2>
            </div>
            <div className="tabular-telemetry mt-3 grid grid-cols-2 gap-3 border-t border-white/15 pt-3 text-xs">
              <div>
                <div className="text-[10px] text-ink-muted">Distance</div>
                <div className="font-semibold text-ink">
                  {formatDistance(summaryDistance, spec.units)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-ink-muted">Elevation Gain</div>
                <div className="font-semibold text-teal-accent">
                  +{formatElevation(summaryElev, spec.units)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-ink-muted">Moving Time</div>
                <div className="font-semibold text-ink">
                  {formatElapsedTime(summaryMoving)}
                </div>
              </div>
              <div>
                <div className="text-[10px] text-ink-muted">Stages</div>
                <div className="font-semibold text-ink">{summaryStages}</div>
              </div>
            </div>
          </div>
        );
      })() : null}

      </FrameLayer>
      </div>
      {spec.photo_card_style === "cinematic_stop" && activePhoto && (activePhoto.opacity > 0 || activePhoto.outgoingPhoto) ? (
        <div data-testid="cinematic-photo-stop" className="pointer-events-none absolute inset-0 z-50 overflow-hidden">
          {(activePhoto.outgoingPhoto ? [activePhoto.outgoingPhoto, activePhoto.photo] : [activePhoto.photo]).map((photo) => (
            <div key={`${photo.id}:${matchedPhotos.indexOf(photo)}`} className="absolute inset-0 overflow-hidden bg-black" style={{
              opacity: photo === activePhoto.photo ? activePhoto.opacity : 1,
            }}>
              <img aria-hidden="true" alt="" src={photo.src} className="absolute inset-0 h-full w-full scale-110 object-cover blur-2xl" />
              <img src={photo.src} alt={photo.caption ?? "Trip photo stop"} className="absolute inset-0 h-full w-full object-contain" />
            </div>
          ))}
        </div>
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
