/** Abortable map waits and 3D terrain, buildings and sky synchronisation. */
import { type Map as MapLibreMap } from "maplibre-gl";
import { TERRAIN_SOURCE_ID, buildTerrariumDemSourceSpec } from "../../../lib/geo/map-config";
import { asSkyCapable, asTerrainCapable } from "./maplibre-internals";

export const BUILDINGS_LAYER_ID = "trip-3d-buildings";
export function waitForAbortableTimeout(ms: number, signal: AbortSignal): Promise<void> {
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

export function raceWithAbort<T>(promise: Promise<T> | undefined, signal: AbortSignal): Promise<T | undefined> {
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

export function waitForMapEvent(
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

export function sync3dBuildingsAndSky(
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
    const terrainCapable = asTerrainCapable(map);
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

    const skyCapable = asSkyCapable(map);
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
