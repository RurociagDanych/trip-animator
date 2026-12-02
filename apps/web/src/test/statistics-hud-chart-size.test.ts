import { describe, expect, it } from "vitest";
import {
  RESOLUTION_PRESETS,
  createDefaultStatisticsPanelConfig,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import {
  ELEVATION_CHART_HEIGHT_PX,
  ELEVATION_CHART_WIDTH_PX,
  elevationChartBoxSize,
  estimateActivityChipWidth,
  estimateMetricCellWidth,
  estimateStatisticsHudSize,
  estimateWeatherMetricWidth,
  hudFrameScaleFactor,
  splitMetricsIntoTwoRows,
  weatherCaptionHeightUnscaledPx,
  weatherCaptionMinWidthUnscaledPx,
} from "../lib/geo/layout";
import drawnWidths from "./fixtures/statistics-hud-text-widths.json";
import { frameOf } from "./overlay-layout-scenarios";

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
    const reserve = Math.ceil(without.width * 0.05) + 4;
    expect(withChart.width).toBeGreaterThanOrEqual(without.width + ELEVATION_CHART_WIDTH_PX + PANEL_BORDER_PX - 4);
    expect(withChart.width).toBeLessThanOrEqual(without.width + ELEVATION_CHART_WIDTH_PX + PANEL_BORDER_PX + reserve);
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
    const one = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 1 }), false, 1920, 1080);
    const double = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 2 }), false, 1920, 1080);
    expect(Math.abs(one.width - half.width - ELEVATION_CHART_WIDTH_PX * 0.5)).toBeLessThanOrEqual(4);
    expect(Math.abs(double.width - one.width - ELEVATION_CHART_WIDTH_PX)).toBeLessThanOrEqual(4);
    expect(double.height).toBe(172);
  });

  it("does not let the text size change the chart", () => {
    const widthAdded = (textSize: number): number =>
      estimateStatisticsHudSize(chartPanel({ text_size: textSize }), false, 1920, 1080).width -
      estimateStatisticsHudSize(chartPanel({ text_size: textSize, elevation_chart_scale: 0.5 }), false, 1920, 1080).width;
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

  it("keeps a default chart panel at or above the floor scale inside a 405x720 frame", () => {
    const size = estimateStatisticsHudSize(chartPanel({ elevation_chart_scale: 2, scale: 2 }), true, 405, 720);
    expect(size.scale).toBeGreaterThanOrEqual(0.35);
    expect(size.width).toBeLessThanOrEqual(405 - 24);
    expect(size.height).toBeLessThanOrEqual(720 - 24);
  });

  it("goes below the floor scale when two rows with the chart do not fit the frame at it", () => {
    const all = Object.keys(drawnWidths.cells) as StatisticMetric[];
    const size = estimateStatisticsHudSize(chartPanel({ metrics: all, text_size: 72 }), true, 720, 1280);
    expect(size.rows).toBe(2);
    expect(size.scale).toBeLessThan(0.35);
    expect(size.width).toBeLessThanOrEqual(720 - 24);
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

const DEFAULT_METRICS = createDefaultStatisticsPanelConfig().metrics;
const MEASURED_METRIC_SETS: Record<string, StatisticMetric[]> = {
  default: DEFAULT_METRICS,
  two: ["speed", "elevation"],
  weather: [...DEFAULT_METRICS, "weather-temperature", "weather-wind"],
  eight: ["trip-day", "distance-travelled", "distance-remaining", "speed", "elevation", "elapsed-time", "grade", "hr"],
  second: ["grade", "hr", "distance-remaining"],
  weatherGrid: ["trip-day", "distance-travelled", "speed", "weather-wind", "weather-conditions", "elapsed-time"],
  all: Object.keys(drawnWidths.cells) as StatisticMetric[],
};

function drawnCellWidth(metric: StatisticMetric, textSize: number): number {
  const widths = (drawnWidths.cells as Record<string, number[]>)[metric];
  if (!widths) throw new Error(`no measured width for ${metric}`);
  return widths[drawnWidths.textSizes.indexOf(textSize)]!;
}

/** Width the metrics block needs in Chromium: padding, chip, cells and the 20 px gaps. */
function drawnRowWidth(metrics: readonly StatisticMetric[], textSize: number, chip: boolean): number {
  const chipWidth = chip ? drawnWidths.chip[drawnWidths.textSizes.indexOf(textSize)]! + 20 : 0;
  const cells = metrics.reduce((sum, metric) => sum + drawnCellWidth(metric, textSize), 0);
  return 32 + chipWidth + cells + Math.max(0, metrics.length - 1) * 20;
}

describe("metrics slot of a panel with an elevation chart against Chromium text widths", () => {
  it("reserves at least the drawn width of every metric cell and of the activity chip", () => {
    const short: string[] = [];
    drawnWidths.textSizes.forEach((textSize, index) => {
      for (const metric of Object.keys(drawnWidths.cells) as StatisticMetric[]) {
        if (estimateMetricCellWidth(metric, textSize) < drawnCellWidth(metric, textSize)) short.push(`${metric} ${textSize}`);
      }
      if (estimateActivityChipWidth(textSize) < drawnWidths.chip[index]!) short.push(`chip ${textSize}`);
    });
    expect(short).toEqual([]);
  });

  it("leaves room for the widest drawn metrics beside the chart at every text size from 12 to 72", () => {
    const tooNarrow: string[] = [];
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const [setName, metrics] of Object.entries(MEASURED_METRIC_SETS))
        for (const chartScale of [0.5, 1, 1.5, 2])
          for (const panelScale of [0.5, 1, 2])
            for (const chip of [false, true])
              for (const textSize of drawnWidths.textSizes) {
                const config = chartPanel({
                  metrics,
                  text_size: textSize,
                  scale: panelScale,
                  elevation_chart_scale: chartScale,
                });
                const size = estimateStatisticsHudSize(config, chip, width, height);
                const rows = size.rows === 2 ? splitMetricsIntoTwoRows(metrics) : [metrics];
                const needed = Math.max(...rows.map((row, index) => drawnRowWidth(row, textSize, chip && index === 0)));
                const slot = size.width / size.scale - elevationChartBoxSize(config).width - PANEL_BORDER_PX;
                const label = `${preset} ${setName} chart ${chartScale} scale ${panelScale} chip ${chip} text ${textSize}`;
                if (slot < needed) tooNarrow.push(`${label}: ${slot.toFixed(1)} < ${needed.toFixed(1)}`);
              }
    }
    expect({ count: tooNarrow.length, first: tooNarrow.slice(0, 5) }).toEqual({ count: 0, first: [] });
  });
});

/** A panel without a chart as the estimator sized it before the calibration, and its rows. */
function uncalibratedSize(
  config: StatisticsPanelConfig,
  chip: boolean,
  frameW: number,
  frameH: number,
): { size: ReturnType<typeof estimateStatisticsHudSize>; unscaledWidth: number; rows: StatisticMetric[][] } {
  const baseScale = config.scale * hudFrameScaleFactor(frameW, frameH);
  const valueFontSize = Math.round(config.text_size * 0.78);
  const labelFontSize = Math.max(9, Math.round(valueFontSize * 0.56));
  const metricWidth = Math.max(66, Math.round(valueFontSize * 4.4));
  const rowWidth = (metrics: readonly StatisticMetric[], withChip: boolean): number =>
    32 +
    (withChip ? 108 : 0) +
    metrics.reduce((sum, metric) => sum + Math.max(metricWidth, estimateWeatherMetricWidth(metric, valueFontSize) ?? 0), 0) +
    Math.max(0, metrics.length - 1) * 20;
  const maxUnscaledW = Math.max(220, (frameW - 24) / Math.max(0.4, baseScale));
  let rows: StatisticMetric[][] = [config.metrics];
  let unscaledW = rowWidth(config.metrics, chip);
  if (unscaledW > maxUnscaledW && config.metrics.length >= 2) {
    const [first, second] = splitMetricsIntoTwoRows(config.metrics);
    rows = [first, second];
    unscaledW = Math.max(rowWidth(first, chip), rowWidth(second, false));
  }
  const rowH = Math.ceil(labelFontSize * 1.25) + Math.ceil(valueFontSize * 1.25) + 4;
  const unscaledH = 22 + rows.length * rowH + (rows.length - 1) * 6;
  const hasWeather = config.metrics.some((metric) => metric.startsWith("weather-"));
  if (hasWeather) unscaledW = Math.max(unscaledW, weatherCaptionMinWidthUnscaledPx(baseScale));
  const maxW = Math.max(160, frameW - 24);
  const maxH = Math.max(120, frameH - 24);
  const fitW = maxW / unscaledW;
  const fitH = maxH / (unscaledH + (hasWeather ? weatherCaptionHeightUnscaledPx(baseScale) : 0));
  const scale = Math.max(0.35, Math.floor(Math.min(baseScale, fitW, fitH) * 100) / 100);
  const height =
    Math.ceil((unscaledH * scale + (hasWeather ? weatherCaptionHeightUnscaledPx(scale) * scale : 0)) / 4) * 4;
  return {
    size: {
      width: Math.min(maxW, Math.ceil((unscaledW * scale) / 4) * 4),
      height: Math.min(maxH, height),
      scale,
      rows: rows.length as 1 | 2,
    },
    unscaledWidth: unscaledW,
    rows,
  };
}

// The estimator never undershoots a measured cell and overshoots it by at most this much.
const MODEL_ERROR_PX_PER_CELL = 2.3;

describe("size of a panel without an elevation chart against Chromium text widths", () => {
  it("changes only where the drawn metrics did not fit the rounded uncalibrated rect, within the model error", () => {
    const changedWithRoom: string[] = [];
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const [setName, metrics] of Object.entries(MEASURED_METRIC_SETS))
        for (const panelScale of [0.5, 1, 2])
          for (const chip of [false, true])
            for (const textSize of drawnWidths.textSizes) {
              const config = panel({ metrics, text_size: textSize, scale: panelScale });
              const before = uncalibratedSize(config, chip, width, height);
              const size = estimateStatisticsHudSize(config, chip, width, height);
              if (JSON.stringify(size) === JSON.stringify(before.size)) continue;
              const needed = Math.max(...before.rows.map((row, index) => drawnRowWidth(row, textSize, chip && index === 0)));
              const modelError = MODEL_ERROR_PX_PER_CELL * (metrics.length + (chip ? 1 : 0));
              if ((needed + modelError) * before.size.scale <= before.size.width)
                changedWithRoom.push(
                  `${preset} ${setName} scale ${panelScale} chip ${chip} text ${textSize}: drawn ${(needed * before.size.scale).toFixed(1)} <= ${before.size.width}`,
                );
            }
    }
    expect({ count: changedWithRoom.length, first: changedWithRoom.slice(0, 5) }).toEqual({ count: 0, first: [] });
  });

  it("does not grow a speed and elevation panel whose drawn width fits the old rect", () => {
    const grown: string[] = [];
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const panelScale of [0.5, 1, 1.5, 2]) {
        const config = panel({ metrics: ["speed", "elevation"], text_size: 16, scale: panelScale });
        const before = uncalibratedSize(config, false, width, height).size;
        const size = estimateStatisticsHudSize(config, false, width, height);
        if (JSON.stringify(size) !== JSON.stringify(before))
          grown.push(`${preset} scale ${panelScale}: ${before.width} -> ${size.width}`);
      }
    }
    expect(grown).toEqual([]);
  });

  it("keeps the old rect when the measured width exceeds it by less than the 4 px rounding", () => {
    for (const textSize of [15, 16]) {
      const config = panel({ metrics: ["speed", "elevation"], text_size: textSize, scale: 1.5 });
      const before = uncalibratedSize(config, true, 1920, 1080).size;
      expect(estimateStatisticsHudSize(config, true, 1920, 1080)).toEqual(before);
    }
  });

  it("reserves the drawn width without the safety margin that a chart panel keeps", () => {
    const withMargin: string[] = [];
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const [setName, metrics] of Object.entries(MEASURED_METRIC_SETS))
        for (const panelScale of [0.5, 1, 2])
          for (const chip of [false, true])
            for (const textSize of drawnWidths.textSizes) {
              const config = panel({ metrics, text_size: textSize, scale: panelScale });
              const before = uncalibratedSize(config, chip, width, height);
              const size = estimateStatisticsHudSize(config, chip, width, height);
              if (size.scale !== before.size.scale || size.rows !== before.size.rows) continue;
              const needed = Math.max(...before.rows.map((row, index) => drawnRowWidth(row, textSize, chip && index === 0)));
              const modelError = MODEL_ERROR_PX_PER_CELL * (metrics.length + (chip ? 1 : 0));
              const limit = Math.ceil((Math.max(before.unscaledWidth, needed + modelError) * size.scale) / 4) * 4;
              if (size.width > limit) withMargin.push(`${preset} ${setName} scale ${panelScale} chip ${chip} text ${textSize}: ${size.width} > ${limit}`);
            }
    }
    expect({ count: withMargin.length, first: withMargin.slice(0, 5) }).toEqual({ count: 0, first: [] });
  });

  it("sizes the default panel at 1920x1080 for its widest drawn values, not 740 px", () => {
    const size = estimateStatisticsHudSize(panel(), true, 1920, 1080);
    expect(size.width).toBeGreaterThanOrEqual(Math.ceil(drawnRowWidth(DEFAULT_METRICS, 24, true)));
    expect(size.width).toBeLessThanOrEqual(712);
  });
});
