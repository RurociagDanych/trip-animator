import type { StyleSpecification } from "maplibre-gl";
import { describe, expect, it } from "vitest";
import {
  CONTOUR_LABEL_LAYER_ID,
  buildMapLibreInitOptions,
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
});

describe("sanitizeMapStyle line symbol stabilization", () => {
  it("stabilizes waterway, water name, and highway line symbol layers without mutating inputs or unrelated symbol layers", () => {
    const waterwayLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const waterNameLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const highwayLayout = { "symbol-placement": "line", "text-field": ["get", "name"] };
    const contourLayout = { "symbol-placement": "line", "text-field": ["get", "ele"] };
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
    const contourLayer = {
      id: CONTOUR_LABEL_LAYER_ID,
      type: "symbol" as const,
      source: "trip-terrain-contours",
      "source-layer": "contours",
      layout: contourLayout,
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
      layers: [waterwayLayer, waterNameLayer, highwayLayer, contourLayer, placeLayer],
    } as unknown as StyleSpecification;

    const sanitized = sanitizeMapStyle(inputStyle, "liberty");
    const byId = new Map(sanitized.layers.map((layer) => [layer.id, layer]));

    for (const id of ["waterway_line_label", "water_name_line_label", "highway-name-major"]) {
      const layer = byId.get(id) as { layout?: Record<string, unknown> } | undefined;
      expect(layer?.layout).toMatchObject({
        "symbol-placement": "line",
        "text-field": ["get", "name"],
        "text-max-angle": 65,
        "text-padding": 1,
        "symbol-avoid-edges": false,
        "text-pitch-alignment": "viewport",
      });
    }

    expect(byId.get(CONTOUR_LABEL_LAYER_ID)).toBe(contourLayer);
    expect(byId.get("place_city")).toBe(placeLayer);

    expect(waterwayLayout).toEqual({ "symbol-placement": "line", "text-field": ["get", "name"] });
    expect(waterNameLayout).toEqual({ "symbol-placement": "line", "text-field": ["get", "name"] });
    expect(highwayLayout).toEqual({ "symbol-placement": "line", "text-field": ["get", "name"] });
    expect(contourLayout).toEqual({ "symbol-placement": "line", "text-field": ["get", "ele"] });
    expect(placeLayout).toEqual({ "text-field": ["get", "name"], "text-size": 14 });
  });
});
