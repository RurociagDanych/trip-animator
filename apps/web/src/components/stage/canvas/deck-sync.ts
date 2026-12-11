/** Helpers that keep the interleaved deck.gl overlay in step with the MapLibre canvas. */
import { type MapboxOverlay } from "@deck.gl/mapbox";
import { type Map as MapLibreMap } from "maplibre-gl";
import { getInterleavedDeck } from "./maplibre-internals";

export function awaitNextAnimationFrames(count = 2): Promise<void> {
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

export function isInterleavedDeckInitialized(map: MapLibreMap, overlay: MapboxOverlay | null): boolean {
  const deck = getInterleavedDeck(map, overlay);
  return !deck || deck.isInitialized !== false;
}

export function syncInterleavedDeckDrawingBuffer(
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

export function syncInterleavedDeck(map: MapLibreMap, overlay: MapboxOverlay | null): boolean {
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
