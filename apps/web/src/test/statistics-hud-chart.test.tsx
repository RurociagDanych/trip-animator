import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatisticsHud } from "../components/stage/StatisticsHud";
import {
  RESOLUTION_PRESETS,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { buildElevationProfile, elevationChartHeaderFontPx } from "../lib/geo/elevation-profile";
import { solveStageLayout } from "../lib/geo/layout";
import { evaluateTimeline } from "../lib/geo/timeline";
import { SCENARIO_STAGE, frameOf } from "./overlay-layout-scenarios";

const CHART_SCALES = [0.5, 1, 1.5, 2];

function chartPanel(patch: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return { ...createDefaultStatisticsPanelConfig(), position: "bottom", elevation_chart: true, ...patch };
}

function placeAndRender(config: StatisticsPanelConfig, width: number, height: number) {
  const spec = createDefaultRenderSpecV2();
  spec.statistics_panels = [config];
  const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
  const placement = solveStageLayout({
    stages: [SCENARIO_STAGE],
    spec,
    evaluated,
    viewportW: width,
    viewportH: height,
    isPreview: false,
    hasActivePhoto: false,
  }).huds[0]!;
  const view = render(
    <StatisticsHud
      config={config}
      units="metric"
      state={evaluated}
      layoutPlacement={placement}
      elevationProfile={buildElevationProfile([SCENARIO_STAGE], evaluated)}
    />,
  );
  return { placement, evaluated, ...view };
}

describe("StatisticsHud with an Elevation Chart", () => {
  it("draws the chart beside the metrics on the configured side", () => {
    const right = placeAndRender(chartPanel({ elevation_chart_side: "right" }), 1920, 1080);
    const rightChildren = [...screen.getByTestId("statistics-hud").children].map((child) => child.getAttribute("data-testid"));
    expect(rightChildren.at(-1)).toBe("hud-elevation-chart");
    right.unmount();

    placeAndRender(chartPanel({ elevation_chart_side: "left" }), 1920, 1080);
    const leftChildren = [...screen.getByTestId("statistics-hud").children].map((child) => child.getAttribute("data-testid"));
    expect(leftChildren[0]).toBe("hud-elevation-chart");
  });

  it("draws no chart without the option and none in a left or right panel", () => {
    placeAndRender(chartPanel({ elevation_chart: false }), 1920, 1080);
    expect(screen.queryByTestId("hud-elevation-chart")).not.toBeInTheDocument();
  });

  it.each(["left", "right"] as const)("ignores the chart option on a %s panel", (position) => {
    placeAndRender(chartPanel({ position }), 1920, 1080);
    expect(screen.queryByTestId("hud-elevation-chart")).not.toBeInTheDocument();
  });

  it("shows the current elevation, grade and range of the whole trip", () => {
    placeAndRender(chartPanel(), 1920, 1080);
    expect(screen.getByTestId("hud-elevation-chart-current")).toHaveTextContent("1200 m");
    expect(screen.getByTestId("hud-elevation-chart-grade")).toHaveTextContent("+1.0%");
    expect(screen.getByTestId("hud-elevation-chart-range")).toHaveTextContent("1200 m–1200 m");
  });

  it("uses the panel text colour for the chart text", () => {
    placeAndRender(chartPanel({ text_color: "#112233" }), 1920, 1080);
    expect(screen.getByTestId("statistics-hud").style.color).toBe("rgb(17, 34, 51)");
  });

  it("keeps the chart box the same for any text size", () => {
    const sizes = [12, 72].map((textSize) => {
      const view = placeAndRender(chartPanel({ text_size: textSize }), 1920, 1080);
      const chart = screen.getByTestId("hud-elevation-chart");
      const size = [chart.style.width, chart.style.height];
      view.unmount();
      return size;
    });
    expect(sizes[0]).toEqual(sizes[1]);
  });

  it("draws the chart box without a profile when the trip has no elevation data", () => {
    const config = chartPanel();
    const spec = createDefaultRenderSpecV2();
    spec.statistics_panels = [config];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
    render(<StatisticsHud config={config} units="metric" state={evaluated} elevationProfile={null} />);
    expect(screen.getByTestId("hud-elevation-chart")).toHaveTextContent("No elevation data");
  });

  it.each(RESOLUTION_PRESETS)("draws the panel box at the placed rect and the chart inside it at %s", (preset) => {
    const { width, height } = frameOf(preset);
    for (const chartScale of CHART_SCALES) {
      for (const position of ["top", "bottom"] as const) {
        const view = placeAndRender(chartPanel({ position, elevation_chart_scale: chartScale }), width, height);
        const hud = screen.getByTestId("statistics-hud");
        const { rect, scale } = view.placement;
        const label = `${preset} ${position} chart ${chartScale}`;
        expect(parseFloat(hud.style.width) * scale, label).toBeCloseTo(rect.width, 2);
        expect(parseFloat(hud.style.height) * scale, label).toBeCloseTo(rect.height, 2);
        const chart = screen.getByTestId("hud-elevation-chart");
        const chartW = parseFloat(chart.style.width);
        const chartH = parseFloat(chart.style.height);
        expect(chartW, label).toBe(Math.round(236 * chartScale));
        expect(chartH, label).toBe(Math.round(84 * chartScale));
        expect(chartW + 2, label).toBeLessThanOrEqual(parseFloat(hud.style.width));
        expect(chartH + 2, label).toBeLessThanOrEqual(parseFloat(hud.style.height));
        view.unmount();
      }
    }
  });

  it.each(RESOLUTION_PRESETS)(
    "keeps the weather caption of a chart panel inside the placed rect at %s",
    (preset) => {
      const { width, height } = frameOf(preset);
      for (const chartScale of CHART_SCALES)
        for (const position of ["top", "bottom"] as const)
          for (const textSize of [12, 24, 48, 72])
            for (const panelScale of [0.5, 1, 2]) {
              const config = chartPanel({
                position,
                elevation_chart_scale: chartScale,
                text_size: textSize,
                scale: panelScale,
                metrics: [...createDefaultStatisticsPanelConfig().metrics, "weather-temperature", "weather-wind"],
              });
              const view = placeAndRender(config, width, height);
              const hud = screen.getByTestId("statistics-hud");
              const caption = screen.getByTestId("hud-weather-caption");
              const { rect, scale } = view.placement;
              const label = `${preset} ${position} chart ${chartScale} text ${textSize} scale ${panelScale}`;
              const boxH = parseFloat(hud.style.height);
              const captionH = parseFloat(caption.style.marginTop) + parseFloat(caption.style.height);
              expect(boxH + captionH, label).toBeCloseTo(rect.height / scale, 2);
              expect(boxH, label).toBeGreaterThanOrEqual(parseFloat(screen.getByTestId("hud-elevation-chart").style.height) + 2);
              expect(parseFloat(hud.style.width) * scale, label).toBeCloseTo(rect.width, 1);
              expect(rect.y + rect.height, label).toBeLessThanOrEqual(height);
              view.unmount();
            }
    },
    30_000,
  );
});

describe("elevationChartHeaderFontPx", () => {
  it("keeps 10 px for the longest metric labels", () => {
    expect(elevationChartHeaderFontPx("8848 m".length + "+12.3%".length + "-100 m–8848 m".length)).toBe(10);
  });

  it("shrinks a little for the longest imperial labels and still fits", () => {
    const chars = "29029 ft".length + "+12.3%".length + "-1000 ft–29029 ft".length;
    const font = elevationChartHeaderFontPx(chars);
    expect(font).toBeLessThan(10);
    expect(font).toBeGreaterThanOrEqual(9);
    expect(chars * font * 0.6 + 28).toBeLessThanOrEqual(212);
  });

  it("never goes below 7 px", () => {
    expect(elevationChartHeaderFontPx(200)).toBe(7);
  });
});
