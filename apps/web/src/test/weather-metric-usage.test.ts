import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, panelUsesWeatherMetric, usesWeatherMetric } from "../lib/api/types";

function panel(enabled: boolean, metrics: string[]) {
  return { ...createDefaultRenderSpecV2().statistics_panels[0]!, enabled, metrics: metrics as never };
}

describe("weather metric usage", () => {
  it("counts a weather metric in an enabled panel", () => {
    expect(panelUsesWeatherMetric(panel(true, ["speed", "weather-wind"]))).toBe(true);
    expect(usesWeatherMetric([panel(true, ["speed"]), panel(true, ["weather-conditions"])])).toBe(true);
  });

  it("ignores a weather metric in a disabled panel", () => {
    expect(panelUsesWeatherMetric(panel(false, ["weather-wind"]))).toBe(false);
    expect(usesWeatherMetric([panel(true, ["speed"]), panel(false, ["weather-wind"])])).toBe(false);
  });

  it("is false without weather metrics", () => {
    expect(usesWeatherMetric([panel(true, ["speed", "elevation"])])).toBe(false);
  });
});
