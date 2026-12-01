import { describe, expect, it } from "vitest";
import { createDefaultStatisticsPanelConfig, type StatisticsPanelConfig } from "../lib/api/types";
import {
  ELEVATION_CHART_HEIGHT_PX,
  ELEVATION_CHART_WIDTH_PX,
  estimateStatisticsHudSize,
} from "../lib/geo/layout";

const PANEL_BORDER_PX = 2;

function panel(overrides: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return { ...createDefaultStatisticsPanelConfig(), position: "bottom", ...overrides };
}

function chartPanel(overrides: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return panel({ elevation_chart: true, ...overrides });
}

describe("statistics panel size with an elevation chart", () => {
  it("draws the chart 236x84 at chart size 1", () => {
    expect([ELEVATION_CHART_WIDTH_PX, ELEVATION_CHART_HEIGHT_PX]).toEqual([236, 84]);
  });

  it("adds the chart width and border to the panel width", () => {
    const without = estimateStatisticsHudSize(panel(), false, 1920, 1080);
    const withChart = estimateStatisticsHudSize(chartPanel(), false, 1920, 1080);
    expect(Math.abs(withChart.width - (without.width + ELEVATION_CHART_WIDTH_PX + PANEL_BORDER_PX))).toBeLessThanOrEqual(4);
    expect(withChart.rows).toBe(1);
    expect(withChart.scale).toBe(1);
  });

  it("makes the panel as tall as the chart when the chart is taller than the metrics", () => {
    const size = estimateStatisticsHudSize(chartPanel(), false, 1920, 1080);
    expect(size.height).toBe(88);
  });

  it("keeps the metrics height when the metrics are taller than the chart", () => {
    const withoutChart = estimateStatisticsHudSize(panel({ text_size: 48 }), false, 1920, 1080);
    const withChart = estimateStatisticsHudSize(chartPanel({ text_size: 48, elevation_chart_scale: 0.5 }), false, 1920, 1080);
    expect(withChart.height).toBe(withoutChart.height);
  });

  it("scales the chart by its own chart size", () => {
    const half = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 0.5 }), false, 1920, 1080);
    const double = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 2 }), false, 1920, 1080);
    const without = estimateStatisticsHudSize(panel(), false, 1920, 1080);
    expect(Math.abs(half.width - (without.width + ELEVATION_CHART_WIDTH_PX * 0.5 + PANEL_BORDER_PX))).toBeLessThanOrEqual(4);
    expect(Math.abs(double.width - (without.width + ELEVATION_CHART_WIDTH_PX * 2 + PANEL_BORDER_PX))).toBeLessThanOrEqual(4);
    expect(double.height).toBe(172);
  });

  it("does not let the text size change the chart", () => {
    const widthAdded = (textSize: number): number =>
      estimateStatisticsHudSize(chartPanel({ text_size: textSize }), false, 1920, 1080).width -
      estimateStatisticsHudSize(panel({ text_size: textSize }), false, 1920, 1080).width;
    expect(Math.abs(widthAdded(12) - widthAdded(40))).toBeLessThanOrEqual(4);
  });

  it("multiplies the chart by the panel scale", () => {
    const size = estimateStatisticsHudSize(chartPanel({ scale: 1.5 }), false, 1920, 1080);
    expect(size.scale).toBe(1.5);
    expect(size.height).toBe(Math.ceil(((ELEVATION_CHART_HEIGHT_PX + PANEL_BORDER_PX) * 1.5) / 4) * 4);
  });

  it("multiplies the chart by the narrow frame factor", () => {
    const landscape = estimateStatisticsHudSize(chartPanel({ metrics: ["speed"] }), false, 1920, 1080);
    const portrait = estimateStatisticsHudSize(chartPanel({ metrics: ["speed"] }), false, 1080, 1920);
    expect(portrait.scale).toBe(1.6);
    expect(portrait.height).toBe(Math.ceil(((ELEVATION_CHART_HEIGHT_PX + PANEL_BORDER_PX) * 1.6) / 4) * 4);
    expect(landscape.height).toBe(88);
  });

  it("wraps the metrics to two rows before it shrinks the chart", () => {
    const withoutChart = estimateStatisticsHudSize(panel(), true, 900, 500);
    const withChart = estimateStatisticsHudSize(chartPanel(), true, 900, 500);
    expect(withoutChart.rows).toBe(1);
    expect(withChart).toMatchObject({ rows: 2, scale: 1 });
  });

  it("shrinks the whole panel proportionally when two rows with the chart do not fit", () => {
    const size = estimateStatisticsHudSize(chartPanel(), true, 600, 500);
    expect(size.rows).toBe(2);
    expect(size.scale).toBeLessThan(1);
    expect(size.width).toBeLessThanOrEqual(600 - 24);
    const chartWidth = ELEVATION_CHART_WIDTH_PX * size.scale;
    expect(chartWidth).toBeGreaterThan(150);
  });

  it("never shrinks the panel below the floor scale and keeps it inside the frame", () => {
    const size = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 2, scale: 2 }), true, 405, 720);
    expect(size.scale).toBeGreaterThanOrEqual(0.35);
    expect(size.width).toBeLessThanOrEqual(405 - 24);
    expect(size.height).toBeLessThanOrEqual(720 - 24);
  });

  it("ignores the chart on a left or right panel", () => {
    for (const position of ["left", "right"] as const) {
      expect(estimateStatisticsHudSize(chartPanel({ position }), false, 1920, 1080)).toEqual(
        estimateStatisticsHudSize(panel({ position }), false, 1920, 1080),
      );
    }
  });

  it("does not depend on the chart side", () => {
    expect(estimateStatisticsHudSize(chartPanel({ elevation_chart_side: "left" }), true, 1920, 1080)).toEqual(
      estimateStatisticsHudSize(chartPanel({ elevation_chart_side: "right" }), true, 1920, 1080),
    );
  });
});
