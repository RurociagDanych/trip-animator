/** Creates and tears down the MapLibre map and deck.gl overlay and keeps style and pixel ratio current. */
import { type Dispatch, type RefObject, type SetStateAction, useEffect, useLayoutEffect, useRef } from "react";
import { MapboxOverlay } from "@deck.gl/mapbox";
import maplibregl from "maplibre-gl";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { is3dCameraActive, type CameraFrame } from "../../../lib/geo/camera";
import { buildMapLibreInitOptions, mapStyleKey, resolveMapStyleUrl, sanitizeMapStyle, type MarkedTrailsStyleOverlay, type TerrainReliefOverlay } from "../../../lib/geo/map-config";
import { ensureTerrainContourProtocol } from "../../../lib/geo/contour-protocol";
import { isMarkedTrailsSourceError } from "../../../lib/geo/marked-trails";
import { addDeckOverlayControl, removeDeckOverlayControl } from "./maplibre-internals";
import { ensureMarkedTrailsProtocol, isOptionalTerrainSourceError } from "./map-sources";
import { syncInterleavedDeckDrawingBuffer } from "./deck-sync";
import { sync3dBuildingsAndSky } from "./map-sync";
import { type FitCameraSnapshot, type ManualCameraState } from "./types";
import { readMapCameraSnapshot } from "./camera-snapshot";

export interface UseMapInstanceArgs {
  spec: RenderSpecV2;
  mapContainerRef: RefObject<HTMLDivElement | null>;
  webglAvailable: boolean;
  mapReadyPromiseRef: RefObject<Promise<void>>;
  cameraFrame: CameraFrame;
  renderMode: "interactive" | "deterministic";
  targetMapPixelRatio: number;
  appliedPixelRatioRef: RefObject<number | null>;
  markedTrailsOverlayRef: RefObject<MarkedTrailsStyleOverlay>;
  terrainReliefOverlayRef: RefObject<TerrainReliefOverlay>;
  mapRef: RefObject<maplibregl.Map | null>;
  overlayRef: RefObject<MapboxOverlay | null>;
  loadedStyleRef: RefObject<string | null>;
  fitAppliedBoundsRef: RefObject<string | null>;
  suppressMoveEventRef: RefObject<boolean>;
  setManualCamera: Dispatch<SetStateAction<ManualCameraState | null>>;
  latestViewRef: RefObject<{ boundsKey: string; progressRatio: number; }>;
  setFailedMarkedTrailsUrl: Dispatch<SetStateAction<string | null>>;
  fitCameraRef: RefObject<FitCameraSnapshot | null>;
  fitFocusAppliedRef: RefObject<boolean>;
  markedTrailsOverlay: MarkedTrailsStyleOverlay;
  terrainReliefOverlay: TerrainReliefOverlay;
  pinModeActive: boolean;
  onMapPinClick: ((lngLat: [number, number]) => void) | undefined;
}

export function useMapInstance({ spec, mapContainerRef, webglAvailable, mapReadyPromiseRef, cameraFrame, renderMode, targetMapPixelRatio, appliedPixelRatioRef, markedTrailsOverlayRef, terrainReliefOverlayRef, mapRef, overlayRef, loadedStyleRef, fitAppliedBoundsRef, suppressMoveEventRef, setManualCamera, latestViewRef, setFailedMarkedTrailsUrl, fitCameraRef, fitFocusAppliedRef, markedTrailsOverlay, terrainReliefOverlay, pinModeActive, onMapPinClick }: UseMapInstanceArgs) {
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
    addDeckOverlayControl(map, overlay);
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
        removeDeckOverlayControl(map, overlay);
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
  }, [targetMapPixelRatio, webglAvailable, renderMode, appliedPixelRatioRef, mapRef, overlayRef, suppressMoveEventRef]);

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
  }, [spec.map_style, markedTrailsOverlay, terrainReliefOverlay, loadedStyleRef, mapRef]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) {
      return;
    }
    sync3dBuildingsAndSky(map, is3dActive, spec.terrain_exaggeration);
  }, [is3dActive, spec.terrain_exaggeration, mapRef]);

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
  }, [pinModeActive, onMapPinClick, webglAvailable, mapRef]);
}
