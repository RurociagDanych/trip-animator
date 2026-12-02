import mlcontour from "maplibre-contour";
import { TERRARIUM_DEM_TILE_URL } from "./map-config";

export const CONTOUR_PROTOCOL_ID = "trip-terrarium-contours";
export const CONTOUR_SOURCE_LAYER = "contours";
export const CONTOUR_ELEVATION_KEY = "ele";
export const CONTOUR_LEVEL_KEY = "level";

const CONTOUR_THRESHOLDS: Record<number, [number, number]> = {
  10: [200, 1000],
  11: [100, 500],
  12: [50, 200],
  13: [20, 100],
  14: [10, 50],
};

interface MapLibreProtocolRegistrar {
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
let contourProtocolRegistered = false;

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
  const source = getSharedDemSource();
  if (!contourProtocolRegistered) {
    source.setupMaplibre(maplibre);
    contourProtocolRegistered = true;
  }
  return buildContourTileUrl();
}

export function buildContourTileUrl(): string {
  return getSharedDemSource().contourProtocolUrl({
    multiplier: 1,
    thresholds: CONTOUR_THRESHOLDS,
    contourLayer: CONTOUR_SOURCE_LAYER,
    elevationKey: CONTOUR_ELEVATION_KEY,
    levelKey: CONTOUR_LEVEL_KEY,
    extent: 4096,
    buffer: 1,
    overzoom: 1,
  });
}
