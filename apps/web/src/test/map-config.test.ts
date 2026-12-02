import type { StyleSpecification } from "maplibre-gl";
import { describe, expect, it } from "vitest";
import {
  CONTOUR_LABEL_LAYER_ID,
  MARKED_TRAILS_LABEL_LAYER_IDS,
  buildMapLibreInitOptions,
  computeMapPixelRatio,
  sanitizeMapStyle,
} from "../lib/geo/map-config";

describe("buildMapLibreInitOptions", () => {
  it("sets fadeDuration to 0 when non-interactive and 200 when interactive or default", () => {
    const container = document.createElement("div");

    const nonInteractive = buildMapLibreInitOptions(container, "liberty", { interactive: false });
    expect(nonInteractive.interactive).toBe(false);
    expect(nonInteractive.fadeDuration).toBe(0);

    const interactive = buildMapLibreInitOptions(container, "liberty", { interactive: true });
    expect(interactive.interactive).toBe(true);
    expect(interactive.fadeDuration).toBe(200);

    const defaultOptions = buildMapLibreInitOptions(container, "liberty");
    expect(defaultOptions.interactive).toBe(true);
    expect(defaultOptions.fadeDuration).toBe(200);
  });

  it("forwards positive finite pixelRatio and omits it when undefined or invalid", () => {
    const container = document.createElement("div");

    const withRatio = buildMapLibreInitOptions(container, "liberty", { pixelRatio: 1.5 });
    expect(withRatio.pixelRatio).toBe(1.5);

    const withoutRatio = buildMapLibreInitOptions(container, "liberty");
    expect("pixelRatio" in withoutRatio).toBe(false);

    const zeroRatio = buildMapLibreInitOptions(container, "liberty", { pixelRatio: 0 });
    expect("pixelRatio" in zeroRatio).toBe(false);

    const negativeRatio = buildMapLibreInitOptions(container, "liberty", { pixelRatio: -2 });
    expect("pixelRatio" in negativeRatio).toBe(false);

    const nanRatio = buildMapLibreInitOptions(container, "liberty", { pixelRatio: Number.NaN });
    expect("pixelRatio" in nanRatio).toBe(false);
  });
});

describe("computeMapPixelRatio", () => {
  it("computes bounded pixel ratios across deterministic and interactive viewports", () => {
    expect(
      computeMapPixelRatio({
        viewportWidth: 1920,
        viewportHeight: 1080,
        renderMode: "deterministic",
        opticalZoomEnabled: true,
        devicePixelRatio: 2,
      }),
    ).toBe(1.5);

    expect(
      computeMapPixelRatio({
        viewportWidth: 1920,
        viewportHeight: 1080,
        renderMode: "deterministic",
        opticalZoomEnabled: false,
        devicePixelRatio: 2,
      }),
    ).toBe(1);

    expect(
      computeMapPixelRatio({
        viewportWidth: 3840,
        viewportHeight: 2160,
        renderMode: "deterministic",
        opticalZoomEnabled: true,
        devicePixelRatio: 2,
      }),
    ).toBe(1);

    expect(
      computeMapPixelRatio({
        viewportWidth: 960,
        viewportHeight: 540,
        renderMode: "interactive",
        opticalZoomEnabled: true,
        devicePixelRatio: 1,
      }),
    ).toBe(1.5);

    expect(
      computeMapPixelRatio({
        viewportWidth: 960,
        viewportHeight: 540,
        renderMode: "interactive",
        opticalZoomEnabled: true,
        devicePixelRatio: 2,
      }),
    ).toBe(2.5);

    const interactiveLarge = computeMapPixelRatio({
      viewportWidth: 1600,
      viewportHeight: 900,
      renderMode: "interactive",
      opticalZoomEnabled: true,
      devicePixelRatio: 2,
    });
    expect(interactiveLarge).toBeLessThanOrEqual(1.92);
    expect(1600 * interactiveLarge).toBeLessThanOrEqual(3072);
    expect(1600 * 900 * interactiveLarge * interactiveLarge).toBeLessThanOrEqual(6_291_456);
  });
});

describe("sanitizeMapStyle symbol stabilization", () => {
  it("stabilizes line and point symbol layers without mutating inputs, shields, or custom layers", () => {
    const waterwayLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const waterNameLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const highwayLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const roadCenterLayout = { "symbol-placement": "line-center", "text-field": ["get", "name"] };
    const riverTokenLayout = {
      "symbol-placement": ["step", ["zoom"], "line", 14, "line-center"],
      "text-field": ["get", "name"],
    };
    const waterPointLayout = { "text-field": ["get", "name"] };
    const passPointLayout = { "text-field": ["get", "name"] };
    const shieldLayout = { "symbol-placement": "line", "text-field": ["get", "ref"] };
    const contourLayout = { "symbol-placement": "line", "text-field": ["get", "ele"] };
    const trailLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const placeLayout = { "text-field": ["get", "name"], "text-size": 14 };

    const waterwayLayer = {
      id: "waterway_line_label",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "waterway",
      layout: waterwayLayout,
    };
    const waterNameLayer = {
      id: "water_name_line_label",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "water_name",
      layout: waterNameLayout,
    };
    const highwayLayer = {
      id: "highway-name-major",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "transportation_name",
      layout: highwayLayout,
    };
    const roadSourceLayer = {
      id: "custom_road_label",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "transportation_name",
      layout: roadCenterLayout,
    };
    const riverTokenLayer = {
      id: "alpine_river_caption",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "custom_layer",
      layout: riverTokenLayout,
    };
    const waterPointLayer = {
      id: "water_name_point_label",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "water_name",
      layout: waterPointLayout,
    };
    const mountainPassLayer = {
      id: "mountain_peak_label",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "mountain_peak",
      layout: passPointLayout,
    };
    const shieldLayer = {
      id: "highway-shield-major",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "transportation_name",
      layout: shieldLayout,
    };
    const waterLineGeometryLayer = {
      id: "waterway_river",
      type: "line" as const,
      source: "openmaptiles",
      "source-layer": "waterway",
    };
    const contourLayer = {
      id: CONTOUR_LABEL_LAYER_ID,
      type: "symbol" as const,
      source: "trip-terrain-contours",
      "source-layer": "contours",
      layout: contourLayout,
    };
    const markedTrailLayer = {
      id: MARKED_TRAILS_LABEL_LAYER_IDS[0],
      type: "symbol" as const,
      source: "trip-marked-trails",
      layout: trailLayout,
    };
    const placeLayer = {
      id: "place_city",
      type: "symbol" as const,
      source: "openmaptiles",
      "source-layer": "place",
      layout: placeLayout,
    };

    const inputStyle = {
      version: 8,
      sources: {
        openmaptiles: {
          type: "vector",
          url: "https://tiles.openfreemap.org/planet",
        },
      },
      layers: [
        waterwayLayer,
        waterNameLayer,
        highwayLayer,
        roadSourceLayer,
        riverTokenLayer,
        waterPointLayer,
        mountainPassLayer,
        shieldLayer,
        waterLineGeometryLayer,
        contourLayer,
        markedTrailLayer,
        placeLayer,
      ],
    } as unknown as StyleSpecification;

    const sanitized = sanitizeMapStyle(inputStyle, "liberty");
    const byId = new Map(sanitized.layers.map((layer) => [layer.id, layer]));

    for (const id of [
      "waterway_line_label",
      "water_name_line_label",
      "highway-name-major",
      "custom_road_label",
      "alpine_river_caption",
    ]) {
      const layer = byId.get(id) as { layout?: Record<string, unknown> } | undefined;
      expect(layer?.layout).toMatchObject({
        "text-max-angle": 65,
        "text-padding": 1,
        "symbol-avoid-edges": false,
      });
      expect(layer?.layout?.["text-pitch-alignment"]).toBeUndefined();
    }

    for (const id of ["water_name_point_label", "mountain_peak_label"]) {
      const layer = byId.get(id) as { layout?: Record<string, unknown> } | undefined;
      expect(layer?.layout).toMatchObject({
        "text-padding": 1,
        "symbol-avoid-edges": false,
        "text-pitch-alignment": "viewport",
      });
      expect(layer?.layout?.["text-max-angle"]).toBeUndefined();
    }

    expect(byId.get("highway-shield-major")).toBe(shieldLayer);
    expect(byId.get("waterway_river")).toBe(waterLineGeometryLayer);
    expect(byId.get(CONTOUR_LABEL_LAYER_ID)).toBe(contourLayer);
    expect(byId.get(MARKED_TRAILS_LABEL_LAYER_IDS[0])).toBe(markedTrailLayer);
    expect(byId.get("place_city")).toBe(placeLayer);

    expect(waterwayLayout).toEqual({ "symbol-placement": "line", "text-field": ["get", "name"] });
    expect(waterPointLayout).toEqual({ "text-field": ["get", "name"] });
    expect(passPointLayout).toEqual({ "text-field": ["get", "name"] });

    const sanitizedTwice = sanitizeMapStyle(sanitized, "liberty");
    expect(sanitizedTwice.layers).toEqual(sanitized.layers);
  });
});
