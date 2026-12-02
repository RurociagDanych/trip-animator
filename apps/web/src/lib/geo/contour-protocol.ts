import mlcontour from "maplibre-contour";
import {
  CONTOUR_ELEVATION_KEY,
  CONTOUR_LEVEL_KEY,
  CONTOUR_SOURCE_LAYER,
  TERRARIUM_DEM_TILE_URL,
} from "./map-config";

export const CONTOUR_PROTOCOL_ID = "trip-terrarium-contours";
export const SHARED_DEM_PROTOCOL_ID = `${CONTOUR_PROTOCOL_ID}-shared`;
export const CONTOUR_TILE_PROTOCOL_ID = `${CONTOUR_PROTOCOL_ID}-contour`;

const CONTOUR_THRESHOLDS: Record<number, [number, number]> = {
  10: [200, 1000],
  11: [100, 500],
  12: [50, 200],
  13: [20, 100],
  14: [10, 50],
};

const CONTOUR_TILE_OPTIONS = {
  multiplier: 1,
  thresholds: CONTOUR_THRESHOLDS,
  contourLayer: CONTOUR_SOURCE_LAYER,
  elevationKey: CONTOUR_ELEVATION_KEY,
  levelKey: CONTOUR_LEVEL_KEY,
  extent: 4096,
  buffer: 1,
  overzoom: 1,
} as const;

export interface MapLibreProtocolRegistrar {
  addProtocol: (
    id: string,
    handler: Parameters<InstanceType<typeof mlcontour.DemSource>["setupMaplibre"]>[0]["addProtocol"] extends (
      id: string,
      handler: infer H,
    ) => void
      ? H
      : never,
  ) => void;
}

let sharedDemSource: InstanceType<typeof mlcontour.DemSource> | null = null;
const registeredMapLibreInstances = new WeakSet<MapLibreProtocolRegistrar>();

function sortedEntries<T>(record: Record<string, T>): [string, T][] {
  const entries = Object.entries(record);
  entries.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return entries;
}

function encodeThresholds(thresholds: Record<number, number | readonly number[]>): string {
  return sortedEntries(thresholds)
    .map(([key, value]) => [key, ...(typeof value === "number" ? [value] : value)].join("*"))
    .join("~");
}

function encodeContourOptions(options: typeof CONTOUR_TILE_OPTIONS): string {
  const { thresholds, ...rest } = options;
  return sortedEntries<string | number>({
    thresholds: encodeThresholds(thresholds),
    ...rest,
  })
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join("&");
}

function getSharedDemSource(): InstanceType<typeof mlcontour.DemSource> {
  if (!sharedDemSource) {
    sharedDemSource = new mlcontour.DemSource({
      url: TERRARIUM_DEM_TILE_URL,
      encoding: "terrarium",
      maxzoom: 15,
      minzoom: 0,
      worker: typeof Worker !== "undefined",
      id: CONTOUR_PROTOCOL_ID,
      cacheSize: 120,
      timeoutMs: 15_000,
    });
  }
  return sharedDemSource;
}

export function ensureTerrainContourProtocol(maplibre: MapLibreProtocolRegistrar): string {
  if (!registeredMapLibreInstances.has(maplibre)) {
    getSharedDemSource().setupMaplibre(maplibre);
    registeredMapLibreInstances.add(maplibre);
  }
  return buildContourTileUrl();
}

export function buildSharedDemTileUrl(): string {
  return `${SHARED_DEM_PROTOCOL_ID}://{z}/{x}/{y}`;
}

export function buildContourTileUrl(): string {
  return `${CONTOUR_TILE_PROTOCOL_ID}://{z}/{x}/{y}?${encodeContourOptions(CONTOUR_TILE_OPTIONS)}`;
}
