/** Typed accessors for the private MapLibre and deck.gl fields the stage canvas depends on. */
import type { MapboxOverlay } from "@deck.gl/mapbox";
import type maplibregl from "maplibre-gl";
import type { Map as MapLibreMap } from "maplibre-gl";

interface InterleavedDeckCanvasContextLike {
  getDrawingBufferSize?: () => [number, number];
  setDrawingBufferSize?: (width: number, height: number) => void;
}

export interface InterleavedDeckLike {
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

export interface TerrainCapableMap {
  getSource?: (id: string) => unknown;
  addSource?: (id: string, spec: unknown) => void;
  setTerrain?: (terrain: { source: string; exaggeration?: number } | null) => void;
}

export interface SkyCapableMap {
  setSky?: (sky: Record<string, unknown> | undefined) => void;
}

/**
 * Reads the deck.gl instance behind an interleaved overlay.
 *
 * `MapboxOverlay._deck` is private; `map.__deck` is set by deck.gl's interleaved
 * integration and is the fallback when the overlay has no instance yet. The
 * deck is needed to resize its drawing buffer and flush layers, neither of
 * which the public overlay API exposes.
 */
export function getInterleavedDeck(
  map: MapLibreMap,
  overlay: MapboxOverlay | null,
): InterleavedDeckLike | undefined {
  return (
    (overlay as unknown as { _deck?: InterleavedDeckLike } | null)?._deck ??
    (map as unknown as { __deck?: InterleavedDeckLike }).__deck
  );
}

/**
 * Reports whether MapLibre has finished label placement.
 *
 * `_placementDirty`, `style.placement.stale` and `style.pauseablePlacement` are
 * private; there is no public event for placement completion, and exports must
 * not capture a frame while symbols are still being re-placed.
 */
export function isMapPlacementSettled(map: MapLibreMap): boolean {
  const internal = map as unknown as MapLibreInternalLike;
  return (
    !internal._placementDirty &&
    !internal.style?.placement?.stale &&
    (internal.style?.pauseablePlacement?.isDone?.() ?? true)
  );
}

/**
 * Forces MapLibre to rebuild its terrain depth buffer on the next frame.
 *
 * `painter.terrainFacilitator.depthDirty` is private; the interleaved deck
 * layers sample that depth buffer, so a stale one misplaces them after a
 * programmatic camera jump.
 */
export function markTerrainDepthDirty(map: MapLibreMap): void {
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

/** Views the map through its optional terrain methods, which test doubles may omit. */
export function asTerrainCapable(map: MapLibreMap): TerrainCapableMap {
  return map as unknown as TerrainCapableMap;
}

/** Views the map through its optional sky method, which test doubles may omit. */
export function asSkyCapable(map: MapLibreMap): SkyCapableMap {
  return map as unknown as SkyCapableMap;
}

/**
 * Adds the deck.gl overlay as a map control.
 *
 * `MapboxOverlay` is typed against the mapbox-gl `IControl`, which is not
 * assignable to the maplibre-gl one even though the runtime contract matches.
 */
export function addDeckOverlayControl(map: MapLibreMap, overlay: MapboxOverlay): void {
  map.addControl(overlay as unknown as maplibregl.IControl);
}

/** Removes a control added by `addDeckOverlayControl`. */
export function removeDeckOverlayControl(map: MapLibreMap, overlay: MapboxOverlay): void {
  map.removeControl(overlay as unknown as maplibregl.IControl);
}

/**
 * Reads the map center without trusting its runtime shape.
 *
 * `getCenter()` is typed as `LngLat`, but test doubles and some wrappers return
 * a bare `[lng, lat]` tuple or omit the method, so callers must validate it.
 */
export function readLooseMapCenter(
  map: MapLibreMap,
): { lng?: number; lat?: number } | [number, number] | null {
  return typeof map.getCenter === "function"
    ? (map.getCenter() as unknown as { lng?: number; lat?: number } | [number, number] | null)
    : null;
}
