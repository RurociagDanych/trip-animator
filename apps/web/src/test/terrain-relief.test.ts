import type { StyleSpecification } from "maplibre-gl";
import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, normalizeRenderSpecV2, type MapStylePreset } from "../lib/api/types";
import { buildMapAttributionCredits, MAPZEN_ELEVATION_CREDIT } from "../lib/geo/map-attribution";
import {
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
  mapStyleKey,
  resolveTerrainReliefOverlay,
  sanitizeMapStyle,
} from "../lib/geo/map-config";

const CONTOUR_URL = "trip-terrarium-contours://terrarium/{z}/{x}/{y}";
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

describe("terrain relief map style injection and z-order", () => {
  it("changes mapStyleKey when hillshade or contour lines toggle", () => {
    const emptyTrails = { markedTrailTypes: [] as const, pmtilesUrl: null };
    const off = mapStyleKey("liberty", emptyTrails, resolveTerrainReliefOverlay("liberty", false, false, null));
    const hill = mapStyleKey("liberty", emptyTrails, resolveTerrainReliefOverlay("liberty", true, false, null));
    const contours = mapStyleKey(
      "liberty",
      emptyTrails,
      resolveTerrainReliefOverlay("liberty", false, true, CONTOUR_URL),
    );
    const both = mapStyleKey(
      "liberty",
      emptyTrails,
      resolveTerrainReliefOverlay("liberty", true, true, CONTOUR_URL),
    );
    expect(new Set([off, hill, contours, both]).size).toBe(4);
  });

  it("places hillshade and contour lines below roads and marked trails and contour labels with symbols", () => {
    const style = sanitizeMapStyle(
      sampleBasemap(),
      "liberty",
      { markedTrailTypes: ["hiking"], pmtilesUrl: PMTILES_URL },
      { showHillshade: true, showContourLines: true, contourTileUrl: CONTOUR_URL },
    );
    const ids = style.layers.map((layer) => layer.id);
    expect(style.sources).toHaveProperty(HILLSHADE_SOURCE_ID);
    expect(style.sources).toHaveProperty(CONTOUR_SOURCE_ID);

    expect(ids.indexOf("water")).toBeLessThan(ids.indexOf(HILLSHADE_LAYER_ID));
    expect(ids.indexOf(HILLSHADE_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LINE_MINOR_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LINE_MAJOR_LAYER_ID)).toBeLessThan(ids.indexOf("road"));
    expect(ids.indexOf("road")).toBeLessThan(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID));
    expect(ids.indexOf(MARKED_TRAILS_HIKING_LAYER_ID)).toBeLessThan(ids.indexOf(CONTOUR_LABEL_LAYER_ID));
    expect(ids.indexOf(CONTOUR_LABEL_LAYER_ID)).toBeLessThan(ids.indexOf("place-label"));
    expect(ids.indexOf("place-label")).toBeLessThan(ids.indexOf(MARKED_TRAILS_LABEL_LAYER_IDS[0]));

    const minor = style.layers.find((l) => l.id === CONTOUR_LINE_MINOR_LAYER_ID);
    const label = style.layers.find((l) => l.id === CONTOUR_LABEL_LAYER_ID);
    expect(minor?.minzoom).toBe(CONTOUR_MIN_ZOOM);
    expect(label?.minzoom).toBe(CONTOUR_LABEL_MIN_ZOOM);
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
