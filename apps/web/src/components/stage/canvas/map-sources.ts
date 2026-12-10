/** Map source error classification, protocol registration and WebGL detection. */
import maplibregl from "maplibre-gl";
import { Protocol } from "pmtiles";
import { CONTOUR_SOURCE_ID, HILLSHADE_SOURCE_ID, TERRAIN_SOURCE_ID } from "../../../lib/geo/map-config";
import { CONTOUR_PROTOCOL_ID } from "../../../lib/geo/contour-protocol";
import { MARKED_TRAILS_PMTILES_PROTOCOL } from "../../../lib/geo/marked-trails";

export const OPTIONAL_TERRAIN_SOURCE_IDS = new Set<string>([
  TERRAIN_SOURCE_ID,
  HILLSHADE_SOURCE_ID,
  CONTOUR_SOURCE_ID,
]);

export function isOptionalTerrainSourceError(event: object): boolean {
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
let markedTrailsProtocolRegistered = false;

export function ensureMarkedTrailsProtocol(): void {
  if (markedTrailsProtocolRegistered) {
    return;
  }
  maplibregl.addProtocol(MARKED_TRAILS_PMTILES_PROTOCOL, new Protocol().tile);
  markedTrailsProtocolRegistered = true;
}
export function isWebGlSupported(): boolean {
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
