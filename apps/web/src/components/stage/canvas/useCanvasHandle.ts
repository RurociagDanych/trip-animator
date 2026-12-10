/** Exposes readiness, settle and export redraw controls through the canvas handle. */
import { type RefObject, useImperativeHandle, useMemo } from "react";
import { type MapboxOverlay } from "@deck.gl/mapbox";
import type maplibregl from "maplibre-gl";
import { type MatchedPhoto } from "../../../lib/geo/photos";
import { type SettlementLabelController } from "../../../lib/geo/settlement-labels";
import { isMapPlacementSettled, markTerrainDepthDirty } from "./maplibre-internals";
import { awaitNextAnimationFrames, isInterleavedDeckInitialized, syncInterleavedDeck } from "./deck-sync";
import { raceWithAbort, waitForAbortableTimeout, waitForMapEvent } from "./map-sync";
import { preloadAndDecodeImages } from "./photo-preload";
import { type TripStageCanvasHandle } from "../TripStageCanvas";

export interface UseCanvasHandleArgs {
  matchedPhotos: readonly MatchedPhoto[];
  controllerRef: RefObject<TripStageCanvasHandle | null> | undefined;
  settlementControllerRef: RefObject<SettlementLabelController | null>;
  mapRef: RefObject<maplibregl.Map | null>;
  overlayRef: RefObject<MapboxOverlay | null>;
  mapReadyPromiseRef: RefObject<Promise<void>>;
  settlementLayersChangedRef: RefObject<boolean>;
}

export function useCanvasHandle({ matchedPhotos, controllerRef, settlementControllerRef, mapRef, overlayRef, mapReadyPromiseRef, settlementLayersChangedRef }: UseCanvasHandleArgs) {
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
    [photoUrlsKey, mapReadyPromiseRef, mapRef, overlayRef, settlementControllerRef, settlementLayersChangedRef],
  );
}
