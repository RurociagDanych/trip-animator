import mlcontour from "maplibre-contour";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  CONTOUR_PROTOCOL_ID,
  CONTOUR_TILE_PROTOCOL_ID,
  SHARED_DEM_PROTOCOL_ID,
  buildContourTileUrl,
  buildSharedDemTileUrl,
  ensureTerrainContourProtocol,
  type MapLibreProtocolRegistrar,
} from "../lib/geo/contour-protocol";
import {
  CONTOUR_ELEVATION_KEY,
  CONTOUR_LEVEL_KEY,
  CONTOUR_SOURCE_LAYER,
  TERRARIUM_DEM_TILE_URL,
} from "../lib/geo/map-config";

describe("contour protocol URL generation and registration", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("builds contour and shared DEM tile URLs deterministically without spawning a Worker", () => {
    const workerSpy = vi.fn();
    vi.stubGlobal("Worker", workerSpy);

    const contourUrl = buildContourTileUrl();
    const sharedUrl = buildSharedDemTileUrl();

    expect(workerSpy).not.toHaveBeenCalled();
    expect(sharedUrl).toBe(`${SHARED_DEM_PROTOCOL_ID}://{z}/{x}/{y}`);
    expect(contourUrl.startsWith(`${CONTOUR_TILE_PROTOCOL_ID}://{z}/{x}/{y}?`)).toBe(true);

    const referenceSource = new mlcontour.DemSource({
      url: TERRARIUM_DEM_TILE_URL,
      encoding: "terrarium",
      maxzoom: 15,
      minzoom: 0,
      worker: false,
      id: `${CONTOUR_PROTOCOL_ID}-ref`,
    });
    const referenceContourUrl = referenceSource
      .contourProtocolUrl({
        multiplier: 1,
        thresholds: {
          10: [200, 1000],
          11: [100, 500],
          12: [50, 200],
          13: [20, 100],
          14: [10, 50],
        },
        contourLayer: CONTOUR_SOURCE_LAYER,
        elevationKey: CONTOUR_ELEVATION_KEY,
        levelKey: CONTOUR_LEVEL_KEY,
        extent: 4096,
        buffer: 1,
        overzoom: 1,
      })
      .replace(`${CONTOUR_PROTOCOL_ID}-ref-contour://`, `${CONTOUR_TILE_PROTOCOL_ID}://`);
    const referenceSharedUrl = referenceSource.sharedDemProtocolUrl.replace(
      `${CONTOUR_PROTOCOL_ID}-ref-shared://`,
      `${SHARED_DEM_PROTOCOL_ID}://`,
    );

    expect(contourUrl).toBe(referenceContourUrl);
    expect(sharedUrl).toBe(referenceSharedUrl);
  });

  it("registers protocols idempotently per MapLibre registrar instance via WeakSet", () => {
    const registrarA: MapLibreProtocolRegistrar = {
      addProtocol: vi.fn(),
    };
    const registrarB: MapLibreProtocolRegistrar = {
      addProtocol: vi.fn(),
    };

    const urlA1 = ensureTerrainContourProtocol(registrarA);
    const urlA2 = ensureTerrainContourProtocol(registrarA);
    expect(urlA1).toBe(buildContourTileUrl());
    expect(urlA2).toBe(urlA1);
    expect(registrarA.addProtocol).toHaveBeenCalledTimes(2);
    expect(registrarA.addProtocol).toHaveBeenCalledWith(SHARED_DEM_PROTOCOL_ID, expect.any(Function));
    expect(registrarA.addProtocol).toHaveBeenCalledWith(CONTOUR_TILE_PROTOCOL_ID, expect.any(Function));

    const urlB1 = ensureTerrainContourProtocol(registrarB);
    const urlB2 = ensureTerrainContourProtocol(registrarB);
    expect(urlB1).toBe(urlA1);
    expect(urlB2).toBe(urlA1);
    expect(registrarB.addProtocol).toHaveBeenCalledTimes(2);
    expect(registrarB.addProtocol).toHaveBeenCalledWith(SHARED_DEM_PROTOCOL_ID, expect.any(Function));
    expect(registrarB.addProtocol).toHaveBeenCalledWith(CONTOUR_TILE_PROTOCOL_ID, expect.any(Function));
  });
});
