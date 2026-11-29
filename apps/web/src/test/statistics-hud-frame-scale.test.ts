import { describe, expect, it } from "vitest";
import {
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { estimateStatisticsHudSize, hudFrameScaleFactor } from "../lib/geo/layout";

const EIGHT: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "distance-remaining",
  "speed",
  "elevation",
  "elapsed-time",
  "grade",
  "hr",
];

function panel(metrics: StatisticMetric[], patch: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return { ...createDefaultStatisticsPanelConfig(), metrics, ...patch };
}

const FIVE = createDefaultStatisticsPanelConfig().metrics;

function valueFontPercentOfWidth(config: StatisticsPanelConfig, w: number, h: number): number {
  const size = estimateStatisticsHudSize(config, false, true, w, null, h);
  const valueFont = Math.round(config.text_size * 0.78);
  return ((valueFont * size.scale) / w) * 100;
}

describe("frame-relative statistics panel size", () => {
  it("enlarges the panel 1.6 times in portrait and square frames only", () => {
    expect(hudFrameScaleFactor(1920, 1080)).toBe(1);
    expect(hudFrameScaleFactor(1280, 720)).toBe(1);
    expect(hudFrameScaleFactor(1080, 1920)).toBe(1.6);
    expect(hudFrameScaleFactor(1080, 1080)).toBe(1.6);
    expect(hudFrameScaleFactor(720, 1280)).toBe(1.6);
    expect(hudFrameScaleFactor(1080, 1350)).toBe(1.6);
  });

  it("draws a five metric panel at scale 1.6 in one row on a 1080x1920 frame", () => {
    const size = estimateStatisticsHudSize(panel(FIVE), false, true, 1080, null, 1920);
    expect(size.scale).toBe(1.6);
    expect(size.rows).toBe(1);
  });

  it("multiplies the configured scale instead of replacing it", () => {
    const size = estimateStatisticsHudSize(panel(FIVE, { scale: 0.5 }), false, true, 1080, null, 1920);
    expect(size.scale).toBe(0.8);
  });

  it("splits eight metrics into two rows at full 1.6 scale on a 1080x1920 frame", () => {
    const size = estimateStatisticsHudSize(panel(EIGHT), false, true, 1080, null, 1920);
    expect(size.rows).toBe(2);
    expect(size.scale).toBe(1.6);
  });

  it("shrinks only after two rows no longer fit on a 720x1280 frame", () => {
    const five = estimateStatisticsHudSize(panel(FIVE), false, true, 720, null, 1280);
    expect(five.rows).toBe(2);
    expect(five.scale).toBe(1.6);
    const eight = estimateStatisticsHudSize(panel(EIGHT), false, true, 720, null, 1280);
    expect(eight.rows).toBe(2);
    expect(eight.scale).toBeLessThan(1.6);
    expect(eight.scale).toBeGreaterThan(1);
  });

  it("keeps the landscape size of the unscaled panel", () => {
    expect(estimateStatisticsHudSize(panel(EIGHT), false, true, 1920, null, 1080)).toMatchObject({
      scale: 1,
      rows: 1,
    });
  });

  it("makes the value font at least 2.5 percent of the frame width in portrait and square frames at the defaults", () => {
    for (const [w, h] of [
      [1080, 1920],
      [1080, 1080],
    ] as const) {
      for (const metrics of [FIVE, EIGHT]) {
        expect(valueFontPercentOfWidth(panel(metrics), w, h)).toBeGreaterThanOrEqual(2.5);
      }
    }
  });

  it("scales the weather caption and its minimum width with the frame factor", () => {
    const config = panel(["weather-temperature", "speed"], { position: "top" as PanelPosition });
    const portrait = estimateStatisticsHudSize(config, false, false, 1080, null, 1920);
    const landscape = estimateStatisticsHudSize(config, false, false, 1920, null, 1080);
    expect(portrait.scale).toBe(1.6);
    expect(portrait.width).toBeGreaterThanOrEqual(Math.round(168 * 1.6) - 4);
    expect(landscape.scale).toBe(1);
  });
});
