import type { StyleSpecification } from "maplibre-gl";
import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, normalizeRenderSpecV2, type MapStylePreset } from "../lib/api/types";
import { buildMapAttributionCredits, MAPZEN_ELEVATION_CREDIT } from "../lib/geo/map-attribution";
import {
  CONTOUR_ELEVATION_KEY,
  CONTOUR_LABEL_LAYER_ID,
  CONTOUR_LABEL_MIN_ZOOM,
  CONTOUR_LINE_MAJOR_LAYER_ID,
  CONTOUR_LINE_MINOR_LAYER_ID,
  CONTOUR_MIN_ZOOM,
  CONTOUR_SOURCE_ID,
  HILLSHADE_LAYER_ID,
  HILLSHADE_SOURCE_ID,
  MARKED_TRAILS_HIKING_LAYER_ID,
  MARKED_TRAILS_LABEL_LAYER_IDS,
  TERRARIUM_DEM_TILE_URL,
  mapStyleKey,
  resolveTerrainReliefOverlay,
  sanitizeMapStyle,
} from "../lib/geo/map-config";

const CONTOUR_URL = "trip-terrarium-contours-contour://{z}/{x}/{y}?buffer=1&contourLayer=contours";
const SHARED_DEM_URL = "trip-terrarium-contours-shared://{z}/{x}/{y}";
const PMTILES_URL = "https://trails.example.test/builds/2026-12-01/marked-trails.pmtiles";

function sampleBasemap(): StyleSpecification {
  return {
    version: 8,
    sources: {
      openmaptiles: {
        type: "vector",
        url: "https://tiles.openfreemap.org/planet",
      },
    },
    layers: [
      { id: "background", type: "background", paint: { "background-color": "#f8fafc" } },
      { id: "water", type: "fill", source: "openmaptiles", "source-layer": "water", paint: {} },
      { id: "road", type: "line", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "place-label", type: "symbol", source: "openmaptiles", "source-layer": "place", layout: {} },
    ],
  } as StyleSpecification;
}

function realisticOpenFreeMapBasemap(preset: MapStylePreset): StyleSpecification {
  const include3dBuildings = preset === "liberty" || preset === "bright";
  return {
    version: 8,
    sources: {
      openmaptiles: {
        type: "vector",
        url: "https://tiles.openfreemap.org/planet",
      },
    },
    layers: [
      { id: "background", type: "background", paint: { "background-color": "#0f172a" } },
      { id: "landcover_wood", type: "fill", source: "openmaptiles", "source-layer": "landcover", paint: {} },
      { id: "water", type: "fill", source: "openmaptiles", "source-layer": "water", paint: {} },
      { id: "waterway_river", type: "line", source: "openmaptiles", "source-layer": "waterway", paint: {} },
      { id: "water_name_line", type: "symbol", source: "openmaptiles", "source-layer": "water_name", layout: {} },
      { id: "landuse_residential", type: "fill", source: "openmaptiles", "source-layer": "landuse", paint: {} },
      { id: "building_footprint", type: "fill", source: "openmaptiles", "source-layer": "building", paint: {} },
      ...(include3dBuildings
        ? [
            {
              id: "building-3d",
              type: "fill-extrusion",
              source: "openmaptiles",
              "source-layer": "building",
              paint: {},
            },
          ]
        : []),
      { id: "aeroway-area", type: "fill", source: "openmaptiles", "source-layer": "aeroway", paint: {} },
      { id: "road_area_pier", type: "fill", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "road_area_pattern", type: "fill", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "highway-area", type: "fill", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "road_casing", type: "line", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "road_major", type: "line", source: "openmaptiles", "source-layer": "transportation", paint: {} },
      { id: "boundary_country", type: "line", source: "openmaptiles", "source-layer": "boundary", paint: {} },
      { id: "road_label", type: "symbol", source: "openmaptiles", "source-layer": "transportation_name", layout: {} },
      { id: "place_label", type: "symbol", source: "openmaptiles", "source-layer": "place", layout: {} },
    ],
  } as StyleSpecification;
}

describe("terrain relief spec normalization", () => {
  it("defaults contour lines and hillshade off on standard styles", () => {
    const defaults = createDefaultRenderSpecV2();
    expect(defaults.show_contour_lines).toBe(false);
    expect(defaults.show_hillshade).toBe(false);

    const normalized = normalizeRenderSpecV2({ map_style: "liberty" });
    expect(normalized.show_contour_lines).toBe(false);
    expect(normalized.show_hillshade).toBe(false);
  });

  it("enables hillshade by default for legacy topo-relief specs and respects explicit false", () => {
    const legacyTopo = normalizeRenderSpecV2({ map_style: "topo-relief" });
    expect(legacyTopo.show_hillshade).toBe(true);
    expect(legacyTopo.show_contour_lines).toBe(false);

    const disabledTopo = normalizeRenderSpecV2({
      map_style: "topo-relief",
      show_hillshade: false,
      show_contour_lines: true,
    });
    expect(disabledTopo.show_hillshade).toBe(false);
    expect(disabledTopo.show_contour_lines).toBe(true);
  });
});

describe("resolveTerrainReliefOverlay", () => {
  it("resolves hillshade defaults, contour URLs, and shared DEM sharing rules", () => {
    expect(resolveTerrainReliefOverlay("topo-relief", undefined, undefined, CONTOUR_URL, SHARED_DEM_URL)).toEqual({
      showHillshade: true,
      showContourLines: false,
      contourTileUrl: null,
      sharedDemTileUrl: null,
    });

    expect(resolveTerrainReliefOverlay("topo-relief", false, true, CONTOUR_URL, SHARED_DEM_URL)).toEqual({
      showHillshade: false,
      showContourLines: true,
      contourTileUrl: CONTOUR_URL,
      sharedDemTileUrl: null,
    });

    expect(resolveTerrainReliefOverlay("liberty", true, true, CONTOUR_URL, SHARED_DEM_URL)).toEqual({
      showHillshade: true,
      showContourLines: true,
      contourTileUrl: CONTOUR_URL,
      sharedDemTileUrl: SHARED_DEM_URL,
    });

    expect(resolveTerrainReliefOverlay("liberty", true, true, null, SHARED_DEM_URL)).toEqual({
      showHillshade: true,
      showContourLines: true,
      contourTileUrl: null,
      sharedDemTileUrl: null,
    });
  });
});

describe("terrain relief map style injection and z-order", () => {
  it("changes mapStyleKey when hillshade or contour lines toggle", () => {
    const emptyTrails = { markedTrailTypes: [] as const, pmtilesUrl: null };
    const off = mapStyleKey("liberty", emptyTrails, resolveTerrainReliefOverlay("liberty", false, false, null));
    const hill = mapStyleKey("liberty", emptyTrails, resolveTerrainReliefOverlay("liberty", true, false, null));
    const contours = mapStyleKey(
      "liberty",
      emptyTrails,
      resolveTerrainReliefOverlay("liberty", false, true, CONTOUR_URL, SHARED_DEM_URL),
    );
    const both = mapStyleKey(
      "liberty",
      emptyTrails,
      resolveTerrainReliefOverlay("liberty", true, true, CONTOUR_URL, SHARED_DEM_URL),
    );
    expect(new Set([off, hill, contours, both]).size).toBe(4);
  });

  it("places hillshade and contour lines below roads and marked trails and contour labels with symbols", () => {
    const style = sanitizeMapStyle(
      sampleBasemap(),
      "liberty",
      { markedTrailTypes: ["hiking"], pmtilesUrl: PMTILES_URL },
      { showHillshade: true, showContourLines: true, contourTileUrl: CONTOUR_URL, sharedDemTileUrl: SHARED_DEM_URL },
    );
    const ids = style.layers.map((layer) => layer.id);
    expect(style.sources).toHaveProperty(HILLSHADE_SOURCE_ID);
    expect(style.sources).toHaveProperty(CONTOUR_SOURCE_ID);

    const contourSource = style.sources[CONTOUR_SOURCE_ID] as { minzoom?: number };
    expect(contourSource.minzoom).toBe(CONTOUR_MIN_ZOOM);

    expect(ids.indexOf("water")).toBeLessThan(ids.indexOf(HILLSHADE_LAYER_ID));
    expect(ids.indexOf(HILLSHADE_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("road"));
    expect(ids.indexOf("road")).toBeLessThan(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID));
    expect(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LABEL_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LABEL_LAYER_ID)).toBeLessThan(ids.indexOf(MARKED_TRAILS_LABEL_LAYER_IDS[0]));
    expect(ids.indexOf(MARKED_TRAILS_LABEL_LAYER_IDS[0])).toBeLessThan(ids.indexOf("place-label"));

    const minor = style.layers.find((l) => l.id === CONTOUR_LINE_MINOR_LAYER_ID);
    const label = style.layers.find((l) => l.id === CONTOUR_LABEL_LAYER_ID) as
      | { minzoom?: number; layout?: Record<string, unknown> }
      | undefined;
    expect(minor?.minzoom).toBe(CONTOUR_MIN_ZOOM);
    expect(label?.minzoom).toBe(CONTOUR_LABEL_MIN_ZOOM);
    expect(label?.layout?.["text-field"]).toEqual([
      "concat",
      ["to-string", ["round", ["get", CONTOUR_ELEVATION_KEY]]],
      " m",
    ]);
  });

  it("maintains exact z-order across realistic OpenFreeMap basemaps", () => {
    const presets: MapStylePreset[] = [
      "liberty",
      "topo-relief",
      "bright",
      "dark",
      "positron",
      "satellite-hybrid",
      "editorial-mono",
    ];
    for (const preset of presets) {
      const style = sanitizeMapStyle(
        realisticOpenFreeMapBasemap(preset),
        preset,
        { markedTrailTypes: ["hiking"], pmtilesUrl: PMTILES_URL },
        {
          showHillshade: true,
          showContourLines: true,
          contourTileUrl: CONTOUR_URL,
          sharedDemTileUrl: SHARED_DEM_URL,
        },
      );
      const ids = style.layers.map((layer) => layer.id);

      expect(ids.indexOf("landuse_residential")).toBeLessThan(ids.indexOf(HILLSHADE_LAYER_ID));
      if (preset === "satellite-hybrid") {
        expect(ids.indexOf("trip-satellite-imagery")).toBeLessThan(ids.indexOf(HILLSHADE_LAYER_ID));
      }
      expect(ids.indexOf(HILLSHADE_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID));
      expect(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID));
      expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("building_footprint"));
      expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("aeroway-area"));
      expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("road_area_pattern"));
      expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("highway-area"));
      expect(ids.indexOf("building_footprint")).toBeLessThan(ids.indexOf("road_casing"));
      expect(ids.indexOf("road_major")).toBeLessThan(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID));
      expect(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LABEL_LAYER_ID));
      expect(ids.indexOf(CONTOUR_LABEL_LAYER_ID)).toBeLessThan(ids.indexOf(MARKED_TRAILS_LABEL_LAYER_IDS[0]));
      expect(ids.indexOf(MARKED_TRAILS_LABEL_LAYER_IDS[0])).toBeLessThan(ids.indexOf("road_label"));
      expect(ids.indexOf("road_label")).toBeLessThan(ids.indexOf("place_label"));
    }
  });

  it("is idempotent under double sanitization", () => {
    const relief = {
      showHillshade: true,
      showContourLines: true,
      contourTileUrl: CONTOUR_URL,
      sharedDemTileUrl: SHARED_DEM_URL,
    };
    const once = sanitizeMapStyle(realisticOpenFreeMapBasemap("liberty"), "liberty", undefined, relief);
    const twice = sanitizeMapStyle(once, "liberty", undefined, relief);

    expect(twice.layers.map((l) => l.id)).toEqual(once.layers.map((l) => l.id));
    expect(twice.layers.filter((l) => l.id === HILLSHADE_LAYER_ID)).toHaveLength(1);
    expect(twice.layers.filter((l) => l.id === CONTOUR_LINE_MINOR_LAYER_ID)).toHaveLength(1);
    expect(twice.layers.filter((l) => l.id === CONTOUR_LINE_MAJOR_LAYER_ID)).toHaveLength(1);
    expect(twice.layers.filter((l) => l.id === CONTOUR_LABEL_LAYER_ID)).toHaveLength(1);
  });

  it("skips contour layers when showContourLines is true but contourTileUrl is null", () => {
    const style = sanitizeMapStyle(
      sampleBasemap(),
      "liberty",
      undefined,
      { showHillshade: true, showContourLines: true, contourTileUrl: null, sharedDemTileUrl: SHARED_DEM_URL },
    );
    expect(style.sources).toHaveProperty(HILLSHADE_SOURCE_ID);
    expect(style.sources).not.toHaveProperty(CONTOUR_SOURCE_ID);
    expect(style.layers.some((l) => l.id === HILLSHADE_LAYER_ID)).toBe(true);
    expect(style.layers.some((l) => l.id === CONTOUR_LINE_MINOR_LAYER_ID)).toBe(false);
    expect(style.layers.some((l) => l.id === CONTOUR_LINE_MAJOR_LAYER_ID)).toBe(false);
    expect(style.layers.some((l) => l.id === CONTOUR_LABEL_LAYER_ID)).toBe(false);

    const hillshadeSource = style.sources[HILLSHADE_SOURCE_ID] as { tiles?: string[] };
    expect(hillshadeSource.tiles).toEqual([TERRARIUM_DEM_TILE_URL]);
  });

  it("uses shared DEM tile URL for hillshade only when both hillshade and contours are active", () => {
    const both = sanitizeMapStyle(
      sampleBasemap(),
      "liberty",
      undefined,
      {
        showHillshade: true,
        showContourLines: true,
        contourTileUrl: CONTOUR_URL,
        sharedDemTileUrl: SHARED_DEM_URL,
      },
    );
    const bothSource = both.sources[HILLSHADE_SOURCE_ID] as { tiles?: string[] };
    expect(bothSource.tiles).toEqual([SHARED_DEM_URL]);

    const hillshadeOnly = sanitizeMapStyle(
      sampleBasemap(),
      "liberty",
      undefined,
      {
        showHillshade: true,
        showContourLines: false,
        contourTileUrl: null,
        sharedDemTileUrl: SHARED_DEM_URL,
      },
    );
    const hillshadeOnlySource = hillshadeOnly.sources[HILLSHADE_SOURCE_ID] as { tiles?: string[] };
    expect(hillshadeOnlySource.tiles).toEqual([TERRARIUM_DEM_TILE_URL]);
  });

  it("allows disabling hillshade on topo-relief and adapts palette for dark styles", () => {
    const topoWithoutHillshade = sanitizeMapStyle(
      sampleBasemap(),
      "topo-relief",
      undefined,
      { showHillshade: false, showContourLines: false, contourTileUrl: null },
    );
    expect(topoWithoutHillshade.layers.some((l) => l.id === HILLSHADE_LAYER_ID)).toBe(false);

    const darkStyle = sanitizeMapStyle(
      sampleBasemap(),
      "dark",
      undefined,
      { showHillshade: true, showContourLines: true, contourTileUrl: CONTOUR_URL },
    );
    const hillshade = darkStyle.layers.find((l) => l.id === HILLSHADE_LAYER_ID) as
      | { paint?: Record<string, unknown> }
      | undefined;
    const major = darkStyle.layers.find((l) => l.id === CONTOUR_LINE_MAJOR_LAYER_ID) as
      | { paint?: Record<string, unknown> }
      | undefined;
    expect(hillshade?.paint?.["hillshade-exaggeration"]).toBe(0.32);
    expect(major?.paint?.["line-color"]).toBe("rgba(241, 245, 249, 0.52)");
  });
});

describe("terrain relief map attribution", () => {
  it("emits Mapzen elevation credit once for any DEM-backed overlay", () => {
    const styles: MapStylePreset[] = ["liberty", "dark", "satellite-hybrid"];
    for (const preset of styles) {
      expect(buildMapAttributionCredits(preset, null, { showHillshade: false, showContourLines: false })).not.toContain(
        MAPZEN_ELEVATION_CREDIT,
      );
      expect(buildMapAttributionCredits(preset, null, { showHillshade: true, showContourLines: false })).toContain(
        MAPZEN_ELEVATION_CREDIT,
      );
      expect(buildMapAttributionCredits(preset, null, { showHillshade: false, showContourLines: true })).toContain(
        MAPZEN_ELEVATION_CREDIT,
      );
      const both = buildMapAttributionCredits(preset, null, { showHillshade: true, showContourLines: true });
      expect(both.filter((credit) => credit === MAPZEN_ELEVATION_CREDIT)).toHaveLength(1);
    }

    const topoBoth = buildMapAttributionCredits("topo-relief", null, {
      showHillshade: true,
      showContourLines: true,
    });
    expect(topoBoth.filter((credit) => credit === MAPZEN_ELEVATION_CREDIT)).toHaveLength(1);
  });
});
