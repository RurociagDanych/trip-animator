import type { Layer, LayersList } from "@deck.gl/core";
import { ArcLayer, PathLayer, PolygonLayer, ScatterplotLayer } from "@deck.gl/layers";
import type { MapboxOverlayProps } from "@deck.gl/mapbox";
import type { MapOptions, RasterDEMSourceSpecification, StyleSpecification } from "maplibre-gl";
import type { ColorByMode, MapStylePreset, MarkedTrailType } from "../api/types";
import { hexToRgbTuple } from "./format";
import type { ClimbProgressMarker, StopMarker, TimelineStage, TransferArcSegment, VisiblePathSegment } from "./timeline";

export const TERRARIUM_DEM_TILE_URL =
  "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png";
export const ESRI_SATELLITE_TILE_URL =
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}";
export const TERRAIN_SOURCE_ID = "trip-terrarium-dem";
export const HILLSHADE_SOURCE_ID = "trip-terrarium-hillshade";
export const HILLSHADE_LAYER_ID = "trip-topo-hillshade";
export const CONTOUR_SOURCE_ID = "trip-terrain-contours";
export const CONTOUR_LINE_MINOR_LAYER_ID = "trip-contour-lines-minor";
export const CONTOUR_LINE_MAJOR_LAYER_ID = "trip-contour-lines-major";
export const CONTOUR_LABEL_LAYER_ID = "trip-contour-labels";
export const CONTOUR_MIN_ZOOM = 10;
export const CONTOUR_LABEL_MIN_ZOOM = 12;
export const CONTOUR_SOURCE_LAYER = "contours";
export const CONTOUR_ELEVATION_KEY = "ele";
export const CONTOUR_LEVEL_KEY = "level";
export const MARKED_TRAILS_SOURCE_ID = "trip-marked-trails";
export const MARKED_TRAILS_HIKING_LAYER_ID = "trip-marked-trails-hiking";
export const MARKED_TRAILS_CYCLING_LAYER_ID = "trip-marked-trails-cycling";
export const MARKED_TRAILS_MTB_LAYER_ID = "trip-marked-trails-mtb";
export const MARKED_TRAILS_LABEL_LAYER_IDS = [
  "trip-marked-trails-hiking-label",
  "trip-marked-trails-cycling-label",
  "trip-marked-trails-mtb-label",
] as const;
const MARKED_TRAILS_MAX_ZOOM = 13;
const MARKED_TRAILS_MIN_ZOOM = 5;
const MARKED_TRAILS_LABEL_MIN_ZOOM = 13;
const MARKED_TRAILS_LABEL_FONT = ["Noto Sans Regular"];
const DARK_LABEL_PRESETS: ReadonlySet<MapStylePreset> = new Set(["dark", "satellite-hybrid"]);

interface MarkedTrailTypeStyle {
  lineLayerId: string;
  labelLayerId: string;
  defaultColour: string;
  dashArray: number[] | null;
  widthScale: number;
}

const MARKED_TRAIL_TYPE_STYLES: Record<MarkedTrailType, MarkedTrailTypeStyle> = {
  hiking: {
    lineLayerId: MARKED_TRAILS_HIKING_LAYER_ID,
    labelLayerId: MARKED_TRAILS_LABEL_LAYER_IDS[0],
    defaultColour: "#b91c1c",
    dashArray: null,
    widthScale: 1,
  },
  cycling: {
    lineLayerId: MARKED_TRAILS_CYCLING_LAYER_ID,
    labelLayerId: MARKED_TRAILS_LABEL_LAYER_IDS[1],
    defaultColour: "#1d4ed8",
    dashArray: [3, 2],
    widthScale: 0.8,
  },
  mtb: {
    lineLayerId: MARKED_TRAILS_MTB_LAYER_ID,
    labelLayerId: MARKED_TRAILS_LABEL_LAYER_IDS[2],
    defaultColour: "#7e22ce",
    dashArray: [4, 2, 1.5, 2],
    widthScale: 0.6,
  },
};
const MARKED_TRAIL_TYPE_ORDER: readonly MarkedTrailType[] = ["hiking", "cycling", "mtb"];

interface NetworkWidthStop {
  zoom: number;
  international: number;
  national: number;
  regional: number;
  local: number;
}

const NETWORK_WIDTHS: NetworkWidthStop[] = [
  { zoom: 5, international: 2, national: 1.5, regional: 1, local: 0.6 },
  { zoom: 9, international: 2.5, national: 2, regional: 1.5, local: 1 },
  { zoom: 13, international: 4, national: 3.25, regional: 2.5, local: 1.75 },
];

const round = (width: number): number => Math.round(width * 100) / 100;

function networkWidthExpression(scale: number): unknown[] {
  const stops = NETWORK_WIDTHS.flatMap((stop) => [
    stop.zoom,
    [
      "match",
      ["get", "network"],
      "international",
      round(stop.international * scale),
      "national",
      round(stop.national * scale),
      "regional",
      round(stop.regional * scale),
      round(stop.local * scale),
    ],
  ]);
  return ["interpolate", ["linear"], ["zoom"], ...stops];
}

export interface MarkedTrailsStyleOverlay {
  markedTrailTypes: readonly MarkedTrailType[];
  pmtilesUrl: string | null;
}

export function resolveMarkedTrailsOverlay(
  markedTrailTypes: readonly MarkedTrailType[],
  pmtilesUrl: string | null,
): MarkedTrailsStyleOverlay {
  return {
    markedTrailTypes,
    pmtilesUrl: markedTrailTypes.length > 0 ? pmtilesUrl : null,
  };
}

export interface TerrainReliefOverlay {
  showHillshade: boolean;
  showContourLines: boolean;
  contourTileUrl?: string | null;
  sharedDemTileUrl?: string | null;
}

export function resolveTerrainReliefOverlay(
  mapStyle: MapStylePreset,
  showHillshade: boolean | undefined,
  showContourLines: boolean | undefined,
  contourTileUrl: string | null,
  sharedDemTileUrl?: string | null,
): TerrainReliefOverlay {
  const hillshade = typeof showHillshade === "boolean" ? showHillshade : mapStyle === "topo-relief";
  const contours = Boolean(showContourLines);
  const useSharedDem = hillshade && contours && Boolean(contourTileUrl) && Boolean(sharedDemTileUrl);
  return {
    showHillshade: hillshade,
    showContourLines: contours,
    contourTileUrl: contours ? contourTileUrl : null,
    sharedDemTileUrl: useSharedDem ? sharedDemTileUrl : null,
  };
}

export function mapStyleKey(
  mapStyle: MapStylePreset,
  overlay: MarkedTrailsStyleOverlay,
  terrainRelief?: TerrainReliefOverlay,
): string {
  const types = MARKED_TRAIL_TYPE_ORDER.filter((type) => overlay.markedTrailTypes.includes(type));
  const reliefKey = terrainRelief
    ? `|${terrainRelief.showHillshade ? "h1" : "h0"}|${terrainRelief.showContourLines ? "c1" : "c0"}|${terrainRelief.contourTileUrl ?? ""}|${terrainRelief.sharedDemTileUrl ?? ""}`
    : "";
  return `${mapStyle}|${overlay.pmtilesUrl ?? ""}|${types.join(",")}${reliefKey}`;
}

export interface TrackFeatureDatum {
  id: string;
  color: [number, number, number];
  path: [number, number][];
}

const OPENFREEMAP_STYLE_URLS: Record<MapStylePreset, string> = {
  liberty: "https://tiles.openfreemap.org/styles/liberty",
  positron: "https://tiles.openfreemap.org/styles/positron",
  bright: "https://tiles.openfreemap.org/styles/bright",
  dark: "https://tiles.openfreemap.org/styles/dark",
  "topo-relief": "https://tiles.openfreemap.org/styles/liberty",
  "satellite-hybrid": "https://tiles.openfreemap.org/styles/dark",
  "editorial-mono": "https://tiles.openfreemap.org/styles/positron",
};

export function resolveMapStyleUrl(styleId: MapStylePreset): string {
  return OPENFREEMAP_STYLE_URLS[styleId] ?? OPENFREEMAP_STYLE_URLS.liberty;
}

export function buildTerrariumDemSourceSpec(
  tileUrl: string = TERRARIUM_DEM_TILE_URL,
): RasterDEMSourceSpecification {
  return {
    type: "raster-dem",
    tiles: [tileUrl],
    tileSize: 256,
    maxzoom: 15,
    encoding: "terrarium",
  };
}

const NUMERIC_COMPARISON_OPS = new Set(["<", "<=", ">", ">="]);

function isBareGetExpr(node: unknown): node is ["get", string, ...unknown[]] {
  return Array.isArray(node) && node[0] === "get" && typeof node[1] === "string";
}

function sanitizeFilterNode(node: unknown): unknown {
  if (!Array.isArray(node) || node.length === 0) {
    return node;
  }
  const op = node[0];
  if (typeof op === "string" && NUMERIC_COMPARISON_OPS.has(op) && node.length === 3) {
    const left = node[1];
    const right = node[2];
    const bareGetters: unknown[] = [];
    if (isBareGetExpr(left)) bareGetters.push(left);
    if (isBareGetExpr(right)) bareGetters.push(right);
    if (bareGetters.length > 0) {
      return [
        "all",
        ...bareGetters.map((g) => ["==", ["typeof", g], "number"]),
        node,
      ];
    }
  }
  return node.map((child, idx) => (idx === 0 ? child : sanitizeFilterNode(child)));
}

function coerceNumericPaintExpr(expr: unknown, fallback: number): unknown {
  if (isBareGetExpr(expr)) {
    return ["case", ["==", ["typeof", expr], "number"], expr, fallback];
  }
  return expr;
}

export function sanitizeMapStyle(
  style: StyleSpecification,
  styleId?: MapStylePreset,
  markedTrails?: MarkedTrailsStyleOverlay,
  terrainRelief?: TerrainReliefOverlay,
): StyleSpecification {
  const basemap = applyBasemapSanitizers(style, styleId);
  const resolvedRelief: TerrainReliefOverlay = terrainRelief ?? {
    showHillshade: styleId === "topo-relief",
    showContourLines: false,
    contourTileUrl: null,
  };
  const withRelief = injectTerrainReliefLayers(basemap, resolvedRelief, styleId);
  return markedTrails ? injectMarkedTrailLayers(withRelief, markedTrails, styleId) : withRelief;
}

const GROUND_FILL_SOURCE_LAYERS = new Set(["landcover", "landuse", "park", "water"]);
const NON_GROUND_FILL_ID_TOKENS = [
  "building",
  "road",
  "highway",
  "aeroway",
  "pier",
  "tunnel",
  "bridge",
];

function isGroundBasemapLayer(layer: StyleSpecification["layers"][number]): boolean {
  if (layer.type === "background" || layer.type === "raster") {
    return true;
  }
  if (layer.type !== "fill") {
    return false;
  }
  const sourceLayer = (layer as { "source-layer"?: string })["source-layer"];
  if (typeof sourceLayer === "string" && sourceLayer.length > 0) {
    return GROUND_FILL_SOURCE_LAYERS.has(sourceLayer);
  }
  const loweredId = layer.id.toLowerCase();
  return !NON_GROUND_FILL_ID_TOKENS.some((token) => loweredId.includes(token));
}

function findReliefInsertIndex(layers: StyleSpecification["layers"]): number {
  const lastGroundIdx = layers.findLastIndex(isGroundBasemapLayer);
  if (lastGroundIdx !== -1) {
    return lastGroundIdx + 1;
  }
  const firstFeatureIdx = layers.findIndex(
    (layer) => layer.type === "line" || layer.type === "fill-extrusion",
  );
  if (firstFeatureIdx !== -1) {
    return firstFeatureIdx;
  }
  return layers.length;
}

function findPostFeatureSymbolInsertIndex(layers: StyleSpecification["layers"]): number {
  const anchorIndex = layers.findLastIndex(
    (layer) =>
      layer.type !== "symbol" &&
      (layer as { "source-layer"?: string })["source-layer"] !== "boundary",
  );
  const nextSymbolOffset = layers
    .slice(anchorIndex + 1)
    .findIndex((layer) => layer.type === "symbol");
  return nextSymbolOffset === -1 ? layers.length : anchorIndex + 1 + nextSymbolOffset;
}

function injectTerrainReliefLayers(
  style: StyleSpecification,
  terrainRelief: TerrainReliefOverlay,
  styleId?: MapStylePreset,
): StyleSpecification {
  if (!style || !Array.isArray(style.layers)) {
    return style;
  }
  const wantHillshade = terrainRelief.showHillshade;
  const wantContours = terrainRelief.showContourLines && Boolean(terrainRelief.contourTileUrl);
  if (!wantHillshade && !wantContours) {
    return style;
  }
  const onDark = styleId !== undefined && DARK_LABEL_PRESETS.has(styleId);
  const nextSources: Record<string, unknown> = { ...(style.sources ?? {}) };
  const layers = [...style.layers];
  const insertIdx = findReliefInsertIndex(layers);
  const reliefLayers: StyleSpecification["layers"] = [];
  const hillshadeTileUrl =
    wantHillshade && wantContours && terrainRelief.sharedDemTileUrl
      ? terrainRelief.sharedDemTileUrl
      : TERRARIUM_DEM_TILE_URL;

  if (wantHillshade && !layers.some((l) => l.id === HILLSHADE_LAYER_ID)) {
    nextSources[HILLSHADE_SOURCE_ID] = buildTerrariumDemSourceSpec(hillshadeTileUrl);
    reliefLayers.push({
      id: HILLSHADE_LAYER_ID,
      type: "hillshade",
      source: HILLSHADE_SOURCE_ID,
      paint: onDark
        ? {
            "hillshade-exaggeration": 0.32,
            "hillshade-shadow-color": "#020617",
            "hillshade-highlight-color": "#cbd5e1",
            "hillshade-accent-color": "#334155",
          }
        : {
            "hillshade-exaggeration": 0.48,
            "hillshade-shadow-color": "#334155",
            "hillshade-highlight-color": "#fef3c7",
            "hillshade-accent-color": "#0f766e",
          },
    } as StyleSpecification["layers"][number]);
  }

  let contourLabelLayer: StyleSpecification["layers"][number] | null = null;
  if (wantContours && terrainRelief.contourTileUrl) {
    nextSources[CONTOUR_SOURCE_ID] = {
      type: "vector",
      tiles: [terrainRelief.contourTileUrl],
      minzoom: CONTOUR_MIN_ZOOM,
      maxzoom: 15,
    };
    if (!layers.some((l) => l.id === CONTOUR_LINE_MINOR_LAYER_ID)) {
      reliefLayers.push({
        id: CONTOUR_LINE_MINOR_LAYER_ID,
        type: "line",
        source: CONTOUR_SOURCE_ID,
        "source-layer": CONTOUR_SOURCE_LAYER,
        minzoom: CONTOUR_MIN_ZOOM,
        filter: ["==", ["get", CONTOUR_LEVEL_KEY], 0],
        paint: {
          "line-color": onDark ? "rgba(226, 232, 240, 0.28)" : "rgba(120, 74, 34, 0.38)",
          "line-width": 0.75,
        },
      } as StyleSpecification["layers"][number]);
    }
    if (!layers.some((l) => l.id === CONTOUR_LINE_MAJOR_LAYER_ID)) {
      reliefLayers.push({
        id: CONTOUR_LINE_MAJOR_LAYER_ID,
        type: "line",
        source: CONTOUR_SOURCE_ID,
        "source-layer": CONTOUR_SOURCE_LAYER,
        minzoom: CONTOUR_MIN_ZOOM,
        filter: [">", ["get", CONTOUR_LEVEL_KEY], 0],
        paint: {
          "line-color": onDark ? "rgba(241, 245, 249, 0.52)" : "rgba(104, 61, 24, 0.65)",
          "line-width": 1.35,
        },
      } as StyleSpecification["layers"][number]);
    }
    if (!layers.some((l) => l.id === CONTOUR_LABEL_LAYER_ID)) {
      contourLabelLayer = {
        id: CONTOUR_LABEL_LAYER_ID,
        type: "symbol",
        source: CONTOUR_SOURCE_ID,
        "source-layer": CONTOUR_SOURCE_LAYER,
        minzoom: CONTOUR_LABEL_MIN_ZOOM,
        filter: [">", ["get", CONTOUR_LEVEL_KEY], 0],
        layout: {
          "symbol-placement": "line",
          "symbol-spacing": 320,
          "text-size": 10,
          "text-font": MARKED_TRAILS_LABEL_FONT,
          "text-field": ["concat", ["to-string", ["round", ["get", CONTOUR_ELEVATION_KEY]]], " m"],
        },
        paint: {
          "text-color": onDark ? "#e2e8f0" : "#6b3e1a",
          "text-halo-color": onDark ? "rgba(15,23,42,0.88)" : "rgba(255,255,255,0.88)",
          "text-halo-width": 1.4,
        },
      } as StyleSpecification["layers"][number];
    }
  }

  if (reliefLayers.length > 0) {
    layers.splice(insertIdx, 0, ...reliefLayers);
  }
  if (contourLabelLayer) {
    const labelInsertIdx = findPostFeatureSymbolInsertIndex(layers);
    layers.splice(labelInsertIdx, 0, contourLabelLayer);
  }

  return {
    ...style,
    sources: nextSources as StyleSpecification["sources"],
    layers,
  };
}

function markedTrailLineLayer(type: MarkedTrailType) {
  const config = MARKED_TRAIL_TYPE_STYLES[type];
  return {
    id: config.lineLayerId,
    type: "line",
    source: MARKED_TRAILS_SOURCE_ID,
    "source-layer": "marked_trails",
    minzoom: MARKED_TRAILS_MIN_ZOOM,
    filter: ["==", ["get", "type"], type],
    layout: { "line-cap": config.dashArray ? "butt" : "round", "line-join": "round" },
    paint: {
      "line-color": ["to-color", ["get", "colour"], config.defaultColour],
      "line-width": networkWidthExpression(config.widthScale),
      "line-opacity": 0.75,
      ...(config.dashArray ? { "line-dasharray": config.dashArray } : {}),
    },
  };
}

function markedTrailLabelLayer(type: MarkedTrailType, styleId?: MapStylePreset) {
  const onDark = styleId !== undefined && DARK_LABEL_PRESETS.has(styleId);
  const config = MARKED_TRAIL_TYPE_STYLES[type];
  return {
    id: config.labelLayerId,
    type: "symbol",
    source: MARKED_TRAILS_SOURCE_ID,
    "source-layer": "marked_trails",
    minzoom: MARKED_TRAILS_LABEL_MIN_ZOOM,
    filter: ["==", ["get", "type"], type],
    layout: {
      "symbol-placement": "line",
      "symbol-spacing": 350,
      "text-field": ["coalesce", ["get", "ref"], ["get", "name"]],
      "text-font": MARKED_TRAILS_LABEL_FONT,
      "text-size": 11,
      "text-max-angle": 65,
      "text-padding": 1,
      "symbol-avoid-edges": false,
    },
    paint: {
      "text-color": onDark ? "#f3f4f6" : "#1f2937",
      "text-halo-color": onDark ? "rgba(17,24,39,0.9)" : "rgba(255,255,255,0.9)",
      "text-halo-width": 1.5,
    },
  };
}

function findMarkedTrailLabelInsertIndex(
  layers: StyleSpecification["layers"],
  startIndex: number,
): number {
  for (let i = startIndex; i < layers.length; i++) {
    const layer = layers[i]!;
    if (
      layer.type === "symbol" &&
      layer.id !== CONTOUR_LABEL_LAYER_ID &&
      !layer.id.startsWith("trip-marked-trails")
    ) {
      return i;
    }
  }
  return layers.length;
}

function injectMarkedTrailLayers(
  style: StyleSpecification,
  overlay: MarkedTrailsStyleOverlay,
  styleId?: MapStylePreset,
): StyleSpecification {
  const enabled = MARKED_TRAIL_TYPE_ORDER.filter((type) => overlay.markedTrailTypes.includes(type));
  if (!overlay.pmtilesUrl || enabled.length === 0) {
    return style;
  }
  const existingIds = new Set(style.layers.map((layer) => layer.id));
  const lineLayers = enabled
    .map(markedTrailLineLayer)
    .filter((layer) => !existingIds.has(layer.id));
  const labelLayers = enabled
    .map((type) => markedTrailLabelLayer(type, styleId))
    .filter((layer) => !existingIds.has(layer.id));
  const layers = [...style.layers];
  const lineInsertIndex = findPostFeatureSymbolInsertIndex(layers);
  if (lineLayers.length > 0) {
    layers.splice(lineInsertIndex, 0, ...(lineLayers as unknown as StyleSpecification["layers"]));
  }
  const labelInsertIndex = findMarkedTrailLabelInsertIndex(
    layers,
    lineInsertIndex + lineLayers.length,
  );
  if (labelLayers.length > 0) {
    layers.splice(labelInsertIndex, 0, ...(labelLayers as unknown as StyleSpecification["layers"]));
  }
  return {
    ...style,
    sources: {
      ...(style.sources ?? {}),
      [MARKED_TRAILS_SOURCE_ID]: {
        type: "vector",
        url: `pmtiles://${overlay.pmtilesUrl}`,
        maxzoom: MARKED_TRAILS_MAX_ZOOM,
      },
    } as StyleSpecification["sources"],
    layers,
  };
}

const STABILIZED_LINE_SYMBOL_IDS = new Set([
  "waterway_line_label",
  "water_name_line_label",
]);
const STABILIZED_POINT_SYMBOL_IDS = new Set([
  "water_name_point_label",
  "water_name",
]);
const STABILIZED_LINE_SYMBOL_SOURCE_LAYERS = new Set([
  "waterway",
  "water_name",
  "water",
  "transportation_name",
  "transportation",
]);
const STABILIZED_POINT_SYMBOL_SOURCE_LAYERS = new Set(["mountain_peak"]);
const STABILIZED_LINE_SYMBOL_ID_TOKENS = [
  "water",
  "river",
  "highway",
  "road",
  "street",
  "motorway",
  "transportation",
];
const STABILIZED_LINE_SYMBOL_LAYOUT = {
  "text-max-angle": 65,
  "text-padding": 1,
  "symbol-avoid-edges": false,
} as const;
const STABILIZED_POINT_SYMBOL_LAYOUT = {
  "text-padding": 1,
  "symbol-avoid-edges": false,
  "text-pitch-alignment": "viewport",
} as const;

function getCandidateLayout(candidate: Record<string, unknown>): Record<string, unknown> | undefined {
  if (candidate.layout && typeof candidate.layout === "object" && !Array.isArray(candidate.layout)) {
    return candidate.layout as Record<string, unknown>;
  }
  return undefined;
}

function isLineSymbolPlacement(value: unknown): boolean {
  if (value === "line" || value === "line-center") {
    return true;
  }
  if (Array.isArray(value)) {
    return value.some((entry) => isLineSymbolPlacement(entry));
  }
  return false;
}

function getStabilizedSymbolLayout(
  candidate: Record<string, unknown>,
): Record<string, unknown> | null {
  if (candidate.type !== "symbol") {
    return null;
  }
  const id = typeof candidate.id === "string" ? candidate.id : "";
  const loweredId = id.toLowerCase();
  if (id.startsWith("trip-") || loweredId.includes("shield")) {
    return null;
  }
  const layout = getCandidateLayout(candidate);
  const placement = layout?.["symbol-placement"];
  const linePlaced = isLineSymbolPlacement(placement);
  const sourceLayer =
    typeof candidate["source-layer"] === "string" ? candidate["source-layer"] : "";

  if (
    STABILIZED_LINE_SYMBOL_IDS.has(id) ||
    (loweredId.startsWith("highway-name-") && placement !== "point")
  ) {
    return STABILIZED_LINE_SYMBOL_LAYOUT;
  }
  if (
    linePlaced &&
    ((sourceLayer.length > 0 && STABILIZED_LINE_SYMBOL_SOURCE_LAYERS.has(sourceLayer)) ||
      STABILIZED_LINE_SYMBOL_ID_TOKENS.some((token) => loweredId.includes(token)))
  ) {
    return STABILIZED_LINE_SYMBOL_LAYOUT;
  }
  if (
    !linePlaced &&
    (STABILIZED_POINT_SYMBOL_IDS.has(id) ||
      (sourceLayer.length > 0 && STABILIZED_POINT_SYMBOL_SOURCE_LAYERS.has(sourceLayer)))
  ) {
    return STABILIZED_POINT_SYMBOL_LAYOUT;
  }
  return null;
}

function applyBasemapSanitizers(
  style: StyleSpecification,
  styleId?: MapStylePreset,
): StyleSpecification {
  if (!style || !Array.isArray(style.layers)) {
    return style;
  }

  const sanitizedLayers = style.layers.map((layer) => {
    const candidate = layer as Record<string, unknown>;
    let changed = false;
    const nextLayer: Record<string, unknown> = { ...candidate };

    if ("filter" in candidate && Array.isArray(candidate.filter)) {
      const sanitizedFilter = sanitizeFilterNode(candidate.filter);
      if (sanitizedFilter !== candidate.filter) {
        nextLayer.filter = sanitizedFilter;
        changed = true;
      }
    }

    if (candidate.type === "fill-extrusion" && candidate.paint && typeof candidate.paint === "object") {
      const paint = candidate.paint as Record<string, unknown>;
      const nextPaint: Record<string, unknown> = { ...paint };
      let paintChanged = false;
      if ("fill-extrusion-height" in paint) {
        const coerced = coerceNumericPaintExpr(paint["fill-extrusion-height"], 12);
        if (coerced !== paint["fill-extrusion-height"]) {
          nextPaint["fill-extrusion-height"] = coerced;
          paintChanged = true;
        }
      }
      if ("fill-extrusion-base" in paint) {
        const coerced = coerceNumericPaintExpr(paint["fill-extrusion-base"], 0);
        if (coerced !== paint["fill-extrusion-base"]) {
          nextPaint["fill-extrusion-base"] = coerced;
          paintChanged = true;
        }
      }
      if (paintChanged) {
        nextLayer.paint = nextPaint;
        changed = true;
      }
    }

    const stabilizedLayout = getStabilizedSymbolLayout(candidate);
    if (stabilizedLayout) {
      const existingLayout = getCandidateLayout(candidate) ?? {};
      nextLayer.layout = {
        ...existingLayout,
        ...stabilizedLayout,
      };
      changed = true;
    }

    return (changed ? nextLayer : layer) as StyleSpecification["layers"][number];
  });

  const baseStyle: StyleSpecification = {
    ...style,
    layers: sanitizedLayers,
  };

  if (styleId === "satellite-hybrid") {
    const nextSources = {
      ...(baseStyle.sources ?? {}),
      "esri-world-imagery": {
        type: "raster",
        tiles: [ESRI_SATELLITE_TILE_URL],
        tileSize: 256,
        maxzoom: 18,
      },
    } as StyleSpecification["sources"];
    const satLayer = {
      id: "trip-satellite-imagery",
      type: "raster",
      source: "esri-world-imagery",
      paint: {
        "raster-opacity": 0.92,
      },
    } as StyleSpecification["layers"][number];
    const filteredLayers = baseStyle.layers
      .filter((l) => l.id !== "trip-satellite-imagery")
      .map((layer) => {
        const rec = layer as unknown as Record<string, unknown>;
        if (rec.type === "fill" || rec.type === "background") {
          const paint = (rec.paint as Record<string, unknown> | undefined) ?? {};
          return {
            ...rec,
            paint: {
              ...paint,
              ...(rec.type === "fill" ? { "fill-opacity": 0.12 } : { "background-opacity": 0 }),
            },
          } as unknown as StyleSpecification["layers"][number];
        }
        return layer;
      });
    const bgIdx = filteredLayers.findIndex((l) => l.type === "background");
    const insertAt = bgIdx >= 0 ? bgIdx + 1 : 0;
    return {
      ...baseStyle,
      sources: nextSources,
      layers: [
        ...filteredLayers.slice(0, insertAt),
        satLayer,
        ...filteredLayers.slice(insertAt),
      ],
    };
  }

  if (styleId === "editorial-mono") {
    const monoLayers = baseStyle.layers.map((layer) => {
      const rec = layer as unknown as Record<string, unknown>;
      const id = String(rec.id ?? "").toLowerCase();
      const paint = (rec.paint as Record<string, unknown> | undefined) ?? {};
      if (rec.type === "background") {
        return {
          ...rec,
          paint: { ...paint, "background-color": "#f8fafc" },
        } as unknown as StyleSpecification["layers"][number];
      }
      if (rec.type === "fill") {
        const isWater = id.includes("water");
        return {
          ...rec,
          paint: {
            ...paint,
            "fill-color": isWater ? "#dbe4ee" : "#eef2f6",
          },
        } as unknown as StyleSpecification["layers"][number];
      }
      if (rec.type === "line") {
        return {
          ...rec,
          paint: {
            ...paint,
            "line-color": id.includes("boundary") || id.includes("border") ? "#94a3b8" : "#cbd5e1",
          },
        } as unknown as StyleSpecification["layers"][number];
      }
      if (rec.type === "symbol") {
        return {
          ...rec,
          paint: {
            ...paint,
            "text-color": "#1e293b",
            "text-halo-color": "#f8fafc",
          },
        } as unknown as StyleSpecification["layers"][number];
      }
      return layer;
    });
    return {
      ...baseStyle,
      layers: monoLayers,
    };
  }

  return baseStyle;
}

export interface MapPixelRatioOptions {
  viewportWidth: number;
  viewportHeight: number;
  renderMode: "interactive" | "deterministic";
  opticalZoomEnabled: boolean;
  devicePixelRatio?: number;
}

export function computeMapPixelRatio(options: MapPixelRatioOptions): number {
  const w = Math.max(1, Number.isFinite(options.viewportWidth) ? options.viewportWidth : 1);
  const h = Math.max(1, Number.isFinite(options.viewportHeight) ? options.viewportHeight : 1);
  const dpr =
    typeof options.devicePixelRatio === "number" &&
    Number.isFinite(options.devicePixelRatio) &&
    options.devicePixelRatio > 0
      ? options.devicePixelRatio
      : typeof window !== "undefined" &&
          Number.isFinite(window.devicePixelRatio) &&
          window.devicePixelRatio > 0
        ? window.devicePixelRatio
        : 1;
  const oversampleFactor = options.opticalZoomEnabled ? 1.5 : 1;
  const desired =
    options.renderMode === "deterministic"
      ? oversampleFactor
      : Math.min(2.5, Math.max(1, dpr) * oversampleFactor);
  const maxDim = options.renderMode === "deterministic" ? 3840 : 3072;
  const maxPixels = options.renderMode === "deterministic" ? 8_294_400 : 6_291_456;
  const dimCap = Math.min(maxDim / w, maxDim / h);
  const pixelCap = Math.sqrt(maxPixels / (w * h));
  const bounded = Math.min(desired, dimCap, pixelCap);
  const floorRatio = options.renderMode === "deterministic" ? 1 : Math.min(1, dpr);
  return Math.max(floorRatio, Math.round(bounded * 100) / 100);
}

export function buildMapLibreInitOptions(
  container: HTMLElement,
  styleId: MapStylePreset,
  options?: {
    pitch?: number;
    bearing?: number;
    interactive?: boolean;
    deferStyle?: boolean;
    pixelRatio?: number;
  },
): MapOptions {
  const interactive = options?.interactive ?? true;
  return {
    container,
    ...(options?.deferStyle ? {} : { style: resolveMapStyleUrl(styleId) }),
    center: [0.225, 0.115],
    zoom: 11,
    pitch: options?.pitch ?? 0,
    bearing: options?.bearing ?? 0,
    interactive,
    attributionControl: false,
    fadeDuration: interactive ? 200 : 0,
    ...(typeof options?.pixelRatio === "number" &&
    Number.isFinite(options.pixelRatio) &&
    options.pixelRatio > 0
      ? { pixelRatio: options.pixelRatio }
      : {}),
    canvasContextAttributes: {
      preserveDrawingBuffer: true,
      antialias: true,
    },
  };
}

export interface PhotoPinDatum {
  id: string;
  position: [number, number];
}

export interface ElevationCurtainPolygonDatum {
  id: string;
  color: [number, number, number, number];
  polygon: [number, number, number][];
}

export interface ElevationRidgeDatum {
  id: string;
  color: [number, number, number];
  path: [number, number, number][];
}

export interface ElevationCurtainData {
  polygons: ElevationCurtainPolygonDatum[];
  ridges: ElevationRidgeDatum[];
}

type PathLayerColor = [number, number, number, number] | ((d: TrackFeatureDatum) => [number, number, number]);

export interface DeckOverlayBuildOptions {
  trackWidthPx?: number;
  markerColorHex?: string;
  stops?: readonly StopMarker[];
  photoPins?: readonly PhotoPinDatum[];
  completedTracks?: readonly VisiblePathSegment[];
  colorBy?: ColorByMode;
  elevationCurtain?: boolean;
  terrainExaggeration?: number;
  elevationStages?: readonly TimelineStage[];
  elevationCurtainData?: ElevationCurtainData | null;
  maxDistanceM?: number;
  transferArcs?: readonly TransferArcSegment[];
  showTransferArcs?: boolean;
  climbPins?: readonly ClimbProgressMarker[];
  showClimbCallouts?: boolean;
}

interface CachedElevationCurtainEntry {
  sig: string;
  byExag: Map<number, ElevationCurtainData>;
}

const ELEVATION_CURTAIN_CACHE = new WeakMap<
  readonly TimelineStage[],
  CachedElevationCurtainEntry
>();
const MAX_CURTAIN_EXAG_ENTRIES = 16;

interface StageCurtain {
  polygons: ElevationCurtainPolygonDatum[];
  ridge: ElevationRidgeDatum | null;
}

interface StageCurtainCacheEntry {
  sig: string;
  minDistM: number;
  maxDistM: number;
  allFinite: boolean;
  byExag: Map<number, StageCurtain>;
}

const STAGE_CURTAIN_CACHE = new WeakMap<TimelineStage, StageCurtainCacheEntry>();

function computeStageCurtain(
  stage: TimelineStage,
  scaleZ: number,
  maxDistanceM: number | undefined,
): StageCurtain {
  const polygons: ElevationCurtainPolygonDatum[] = [];
  const stageRgb = hexToRgbTuple(stage.color, [56, 189, 248]);
  const pts = stage.points.filter(
    (p) =>
      p.elevM !== null &&
      Number.isFinite(p.elevM) &&
      (maxDistanceM === undefined || p.globalDistM <= maxDistanceM + 1),
  );
  if (pts.length < 2) return { polygons, ridge: null };

  const stride = Math.max(1, Math.floor(pts.length / 240));
  const sampled = pts.filter((_, i) => i % stride === 0 || i === pts.length - 1);
  const ridgePath: [number, number, number][] = [];

  for (let i = 0; i < sampled.length; i++) {
    const p = sampled[i]!;
    const z = Math.max(20, (p.elevM ?? 0) * scaleZ);
    ridgePath.push([p.lonUnwrapped, p.lat, z]);
    if (i > 0) {
      const prev = sampled[i - 1]!;
      if (prev.segmentIdx !== p.segmentIdx) continue;
      const zPrev = Math.max(20, (prev.elevM ?? 0) * scaleZ);
      polygons.push({
        id: `${stage.id}-curtain-${i}`,
        color: [stageRgb[0], stageRgb[1], stageRgb[2], 75],
        polygon: [
          [prev.lonUnwrapped, prev.lat, zPrev],
          [p.lonUnwrapped, p.lat, z],
          [p.lonUnwrapped, p.lat, 0],
          [prev.lonUnwrapped, prev.lat, 0],
        ],
      });
    }
  }

  return {
    polygons,
    ridge: ridgePath.length >= 2 ? { id: `${stage.id}-ridge`, color: stageRgb, path: ridgePath } : null,
  };
}

function getStageCurtainEntry(stage: TimelineStage): StageCurtainCacheEntry {
  const sig = `${stage.id}:${stage.color}:${stage.points.length}`;
  let entry = STAGE_CURTAIN_CACHE.get(stage);
  if (!entry || entry.sig !== sig) {
    let minDistM = Infinity;
    let maxDistM = -Infinity;
    let allFinite = true;
    for (const p of stage.points) {
      if (!Number.isFinite(p.globalDistM)) allFinite = false;
      if (p.globalDistM < minDistM) minDistM = p.globalDistM;
      if (p.globalDistM > maxDistM) maxDistM = p.globalDistM;
    }
    entry = { sig, minDistM, maxDistM, allFinite, byExag: new Map() };
    STAGE_CURTAIN_CACHE.set(stage, entry);
  }
  return entry;
}

export interface ElevationCurtainLayers {
  completed: ElevationCurtainData;
  active: ElevationCurtainData;
}

const EMPTY_CURTAIN: ElevationCurtainData = { polygons: [], ridges: [] };
const COMPLETED_CURTAIN_CACHE = new WeakMap<
  readonly TimelineStage[],
  Map<string, ElevationCurtainData>
>();

function getCompleteStageCurtain(
  stage: TimelineStage,
  entry: StageCurtainCacheEntry,
  exaggeration: number,
  scaleZ: number,
): StageCurtain {
  let cached = entry.byExag.get(exaggeration);
  if (!cached) {
    cached = computeStageCurtain(stage, scaleZ, undefined);
    if (entry.byExag.size >= MAX_CURTAIN_EXAG_ENTRIES) {
      const oldestKey = entry.byExag.keys().next().value;
      if (oldestKey !== undefined) entry.byExag.delete(oldestKey);
    }
    entry.byExag.set(exaggeration, cached);
  }
  return cached;
}

function collectCurtain(curtains: readonly StageCurtain[]): ElevationCurtainData {
  const polygons: ElevationCurtainPolygonDatum[] = [];
  const ridges: ElevationRidgeDatum[] = [];
  for (const curtain of curtains) {
    for (const polygon of curtain.polygons) polygons.push(polygon);
    if (curtain.ridge) ridges.push(curtain.ridge);
  }
  return { polygons, ridges };
}

function computeElevationCurtainLayers(
  stages: readonly TimelineStage[],
  exaggeration: number,
  maxDistanceM: number | undefined,
  stabilizeCompleted: boolean,
): ElevationCurtainLayers {
  const scaleZ = Math.max(0.5, exaggeration) * 1.5;
  const completedStages: TimelineStage[] = [];
  const activeCurtains: StageCurtain[] = [];
  // Only a leading run of complete stages may be split off: moving a later complete stage below an earlier partial one would change the fill stacking.
  let completedPrefixOpen = true;

  for (const stage of stages) {
    const entry = getStageCurtainEntry(stage);
    // A stage whose every point passes the distance filter equals its unfiltered curtain, so it is cacheable.
    // NaN distances fail the filter but are invisible to the min/max scan, so such a stage is never complete.
    const complete =
      maxDistanceM === undefined || (entry.allFinite && entry.maxDistM <= maxDistanceM + 1);
    if (complete && completedPrefixOpen) {
      completedStages.push(stage);
      continue;
    }
    let curtain: StageCurtain;
    if (complete) {
      curtain = getCompleteStageCurtain(stage, entry, exaggeration, scaleZ);
    } else if (maxDistanceM !== undefined && entry.minDistM > maxDistanceM + 1) {
      continue;
    } else {
      curtain = computeStageCurtain(stage, scaleZ, maxDistanceM);
    }
    if (curtain.polygons.length === 0 && !curtain.ridge) continue;
    completedPrefixOpen = false;
    activeCurtains.push(curtain);
  }

  const buildCompleted = () =>
    collectCurtain(
      completedStages.map((stage) =>
        getCompleteStageCurtain(stage, getStageCurtainEntry(stage), exaggeration, scaleZ),
      ),
    );
  let completed = EMPTY_CURTAIN;
  if (completedStages.length > 0) {
    if (!stabilizeCompleted) {
      completed = buildCompleted();
    } else {
      const key = `${exaggeration}|${completedStages.map((s) => `${s.id}:${s.color}:${s.points.length}`).join("|")}`;
      let byKey = COMPLETED_CURTAIN_CACHE.get(stages);
      if (!byKey) {
        byKey = new Map();
        COMPLETED_CURTAIN_CACHE.set(stages, byKey);
      }
      let cached = byKey.get(key);
      if (!cached) {
        cached = buildCompleted();
        if (byKey.size >= MAX_CURTAIN_EXAG_ENTRIES) {
          const oldestKey = byKey.keys().next().value;
          if (oldestKey !== undefined) byKey.delete(oldestKey);
        }
        byKey.set(key, cached);
      }
      completed = cached;
    }
  }
  return { completed, active: collectCurtain(activeCurtains) };
}

function computeElevationCurtainData(
  stages: readonly TimelineStage[],
  exaggeration: number,
  maxDistanceM: number | undefined,
): ElevationCurtainData {
  const { completed, active } = computeElevationCurtainLayers(stages, exaggeration, maxDistanceM, false);
  return {
    polygons: [...completed.polygons, ...active.polygons],
    ridges: [...completed.ridges, ...active.ridges],
  };
}

/** Splits the curtain into stages the distance limit fully covers (stable arrays, cached) and the rest. */
export function buildElevationCurtainLayers(
  stages: readonly TimelineStage[],
  exaggeration: number,
  maxDistanceM?: number,
): ElevationCurtainLayers {
  const normalizedExag = Math.max(0.5, Number.isFinite(exaggeration) ? exaggeration : 1.4);
  return computeElevationCurtainLayers(stages, normalizedExag, maxDistanceM, true);
}

export function buildElevationCurtainData(
  stages: readonly TimelineStage[],
  exaggeration: number,
  maxDistanceM?: number,
): ElevationCurtainData {
  const normalizedExag = Math.max(0.5, Number.isFinite(exaggeration) ? exaggeration : 1.4);
  if (maxDistanceM !== undefined) {
    return computeElevationCurtainData(stages, normalizedExag, maxDistanceM);
  }

  const sig = stages.map((s) => `${s.id}:${s.color}:${s.points.length}`).join("|");
  let entry = ELEVATION_CURTAIN_CACHE.get(stages);
  if (!entry || entry.sig !== sig) {
    entry = { sig, byExag: new Map() };
    ELEVATION_CURTAIN_CACHE.set(stages, entry);
  }

  const cached = entry.byExag.get(normalizedExag);
  if (cached) {
    return cached;
  }

  const computed = computeElevationCurtainData(stages, normalizedExag, undefined);
  if (entry.byExag.size >= MAX_CURTAIN_EXAG_ENTRIES) {
    const oldestKey = entry.byExag.keys().next().value;
    if (oldestKey !== undefined) {
      entry.byExag.delete(oldestKey);
    }
  }
  entry.byExag.set(normalizedExag, computed);
  return computed;
}

/** Returns a function that keeps handing back the previous array while its elements stay equal. */
export function createArrayStabilizer<T>(
  isEqual: (a: T, b: T) => boolean = Object.is,
): (next: readonly T[]) => readonly T[] {
  let previous: readonly T[] | null = null;
  return (next) => {
    if (previous && shallowEqualArrays(previous, next, isEqual)) {
      return previous;
    }
    previous = next;
    return next;
  };
}

function shallowEqualArrays<T>(
  a: readonly T[],
  b: readonly T[],
  isEqual: (x: T, y: T) => boolean,
): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (!isEqual(a[i]!, b[i]!)) return false;
  }
  return true;
}

// Deck.gl compares `data` by identity; an element-wise comparator keeps buffers when only the array was rebuilt.
function sameElements<T>(next: unknown, previous: unknown): boolean {
  return shallowEqualArrays(next as readonly T[], previous as readonly T[], Object.is);
}

export function buildDeckOverlayProps(
  tracks: readonly VisiblePathSegment[] | readonly TrackFeatureDatum[],
  markerPosition: [number, number],
  options?: DeckOverlayBuildOptions,
): MapboxOverlayProps {
  const widthPx = options?.trackWidthPx ?? 5;
  const markerRgb = hexToRgbTuple(options?.markerColorHex ?? "#FFFFFF", [255, 255, 255]);
  const reachedStops = (options?.stops ?? []).filter((s) => s.reached);
  const photoPins = options?.photoPins ?? [];
  const layers: Layer[] = [];

  if (
    options?.elevationCurtain &&
    (options.elevationCurtainData || (options.elevationStages && options.elevationStages.length > 0))
  ) {
    // Without a distance limit the whole curtain is one cached object already, so it stays in the plain layers.
    const progressive = !options.elevationCurtainData && options.maxDistanceM !== undefined;
    const layersData: ElevationCurtainLayers = progressive
      ? buildElevationCurtainLayers(
          options.elevationStages!,
          options.terrainExaggeration ?? 1.4,
          options.maxDistanceM,
        )
      : {
          completed: EMPTY_CURTAIN,
          active:
            options.elevationCurtainData ??
            buildElevationCurtainData(options.elevationStages!, options.terrainExaggeration ?? 1.4),
        };
    const curtainLayer = (id: string, data: readonly ElevationCurtainPolygonDatum[]) =>
      new PolygonLayer<ElevationCurtainPolygonDatum>({
        id,
        data,
        getPolygon: (d) => d.polygon,
        getFillColor: (d) => d.color,
        extruded: false,
        stroked: false,
        filled: true,
      });
    const ridgeLayer = (id: string, data: readonly ElevationRidgeDatum[]) =>
      new PathLayer<ElevationRidgeDatum>({
        id,
        data,
        getPath: (d) => d.path,
        getColor: (d) => d.color,
        getWidth: Math.max(2, widthPx * 0.75),
        widthUnits: "pixels",
        capRounded: true,
        jointRounded: true,
      });
    const { completed, active } = layersData;
    if (completed.polygons.length > 0) {
      layers.push(curtainLayer("trip-elevation-curtain-done", completed.polygons));
    }
    if (active.polygons.length > 0) {
      layers.push(curtainLayer("trip-elevation-curtain", active.polygons));
    }
    if (completed.ridges.length > 0) {
      layers.push(ridgeLayer("trip-elevation-ridge-done", completed.ridges));
    }
    if (active.ridges.length > 0) {
      layers.push(ridgeLayer("trip-elevation-ridge", active.ridges));
    }
  }

  const completedTracks = (options?.completedTracks ?? []) as readonly TrackFeatureDatum[];
  const activeTracks = tracks as readonly TrackFeatureDatum[];
  const routeLayer = (
    id: string,
    data: readonly TrackFeatureDatum[],
    getColor: PathLayerColor,
    width: number,
  ) =>
    new PathLayer<TrackFeatureDatum>({
      id,
      data,
      dataComparator: sameElements,
      getPath: (d) => d.path,
      getColor,
      getWidth: width,
      widthUnits: "pixels",
      capRounded: true,
      jointRounded: true,
    });
  const casingColor: PathLayerColor = [13, 19, 25, 190];
  const pathColor: PathLayerColor = (d) => d.color;

  // All casings stay below all paths, and completed data precedes active data, which reproduces the single-layer order.
  layers.push(
    routeLayer("trip-route-casing-done", completedTracks, casingColor, widthPx + 3),
    routeLayer("trip-route-casing", activeTracks, casingColor, widthPx + 3),
    routeLayer("trip-route-paths-done", completedTracks, pathColor, widthPx),
    routeLayer("trip-route-paths", activeTracks, pathColor, widthPx),
  );

  if (options?.showTransferArcs !== false && options?.transferArcs && options.transferArcs.length > 0) {
    const visibleArcs = options.transferArcs.filter((arc) => arc.reached);
    if (visibleArcs.length > 0) {
      layers.push(
        new ArcLayer<TransferArcSegment>({
          id: "trip-transfer-arcs",
          data: visibleArcs,
          getSourcePosition: (d) => d.fromPosition,
          getTargetPosition: (d) => d.toPosition,
          getSourceColor: [56, 189, 248, 220],
          getTargetColor: [245, 158, 11, 220],
          getWidth: 2.5,
          getHeight: 0.35,
          greatCircle: true,
        }),
      );
    }
  }

  if (reachedStops.length > 0) {
    layers.push(
      new ScatterplotLayer<StopMarker>({
        id: "trip-overnight-stops",
        data: reachedStops,
        getPosition: (d) => d.position,
        getFillColor: [20, 28, 36, 240],
        getLineColor: [245, 158, 11, 255],
        lineWidthMinPixels: 2,
        stroked: true,
        radiusUnits: "pixels",
        getRadius: 8,
      }),
    );
  }

  if (options?.showClimbCallouts !== false && options?.climbPins && options.climbPins.length > 0) {
    const reachedClimbs = options.climbPins.filter((c) => c.reached && c.summitName);
    if (reachedClimbs.length > 0) {
      layers.push(
        new ScatterplotLayer<ClimbProgressMarker>({
          id: "trip-climb-pins",
          data: reachedClimbs,
          getPosition: (d) => d.summitPosition,
          getFillColor: [249, 115, 22, 235],
          getLineColor: [255, 255, 255, 255],
          lineWidthMinPixels: 2,
          stroked: true,
          radiusUnits: "pixels",
          getRadius: 7,
        }),
      );
    }
  }

  if (photoPins.length > 0) {
    layers.push(
      new ScatterplotLayer<PhotoPinDatum>({
        id: "trip-photo-pins",
        data: photoPins,
        dataComparator: sameElements,
        getPosition: (d) => d.position,
        getFillColor: [15, 23, 42, 235],
        getLineColor: [56, 189, 248, 255],
        lineWidthMinPixels: 2,
        stroked: true,
        radiusUnits: "pixels",
        getRadius: 8,
      }),
    );
  }

  layers.push(
    new ScatterplotLayer<{ position: [number, number] }>({
      id: "trip-active-marker-halo",
      data: [{ position: markerPosition }],
      getPosition: (d) => d.position,
      getFillColor: [245, 158, 11, 80],
      stroked: false,
      radiusUnits: "pixels",
      getRadius: Math.max(12, widthPx * 2.2),
    }),
    new ScatterplotLayer<{ position: [number, number] }>({
      id: "trip-active-marker",
      data: [{ position: markerPosition }],
      getPosition: (d) => d.position,
      getFillColor: markerRgb,
      getLineColor: [13, 19, 25, 255],
      lineWidthMinPixels: 2.5,
      stroked: true,
      radiusUnits: "pixels",
      getRadius: Math.max(6, widthPx * 1.15),
    }),
  );

  return {
    interleaved: true,
    layers: layers as LayersList,
  };
}
