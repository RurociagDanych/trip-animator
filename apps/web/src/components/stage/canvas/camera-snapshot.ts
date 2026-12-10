/** Reads a sanitized camera snapshot from a MapLibre map. */
import { type Map as MapLibreMap } from "maplibre-gl";
import { type ViewportPadding } from "../../../lib/geo/layout";
import { readLooseMapCenter } from "./maplibre-internals";
import { type ProjectedCameraSnapshot } from "./types";

export function readMapCameraSnapshot(map: MapLibreMap): ProjectedCameraSnapshot | null {
  const rawCenter = readLooseMapCenter(map);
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
