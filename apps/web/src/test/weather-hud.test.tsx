import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatisticsHud } from "../components/stage/StatisticsHud";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import {
  estimateStatisticsHudSize,
  solveStageLayout,
  WEATHER_CAPTION_HEIGHT_PX,
} from "../lib/geo/layout";
import type { EvaluatedTimelineState, TimelinePoint, TimelineStage } from "../lib/geo/timeline";
import { evaluateTimeline } from "../lib/geo/timeline";
import type { EvaluatedWeather } from "../lib/geo/weather";

const WEATHER_METRICS: StatisticMetric[] = [
  "weather-temperature",
  "weather-conditions",
  "weather-wind",
  "weather-precipitation",
];

function panel(metrics: StatisticMetric[], patch: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return { ...createDefaultStatisticsPanelConfig(), enabled: true, metrics, ...patch };
}

function makeState(weather: EvaluatedWeather | null): EvaluatedTimelineState {
  return {
    progressRatio: 0.5,
    activeStageIndex: 0,
    activeStage: null,
    markerPosition: [0.5, 0.3],
    previousPosition: [0.5, 0.3],
    elevM: 100,
    speedMps: 5,
    gradePct: 0,
    distanceTravelledM: 1000,
    distanceRemainingM: 1000,
    totalDistanceM: 2000,
    elapsedSeconds: 100,
    currentTsUtcMs: Date.parse("2040-07-01T10:00:00Z"),
    visiblePaths: [],
    overnightStops: [],
    bounds: [0.4, 0.2, 0.6, 0.4],
    weather,
  };
}

const RAINY: EvaluatedWeather = {
  temperatureC: 21.4,
  windSpeedKmh: 16.09344,
  windDirectionDeg: 270,
  precipitationMm: 2.54,
  condition: "Rain, Overcast",
  icon: "rain",
};

describe("StatisticsHud weather metrics", () => {
  it("shows weather values in metric units", () => {
    render(<StatisticsHud config={panel(WEATHER_METRICS)} units="metric" state={makeState(RAINY)} showActivityChip={false} />);
    expect(screen.getByText("Temperature")).toBeInTheDocument();
    expect(screen.getByText("Conditions")).toBeInTheDocument();
    expect(screen.getByText("Wind")).toBeInTheDocument();
    expect(screen.getByText("Precipitation")).toBeInTheDocument();
    expect(screen.getByText("21°C")).toBeInTheDocument();
    expect(screen.getByText("Rain, Overcast")).toBeInTheDocument();
    expect(screen.getByText("16.1 km/h")).toBeInTheDocument();
    expect(screen.getByText("2.5 mm")).toBeInTheDocument();
  });

  it("shows weather values in imperial units", () => {
    render(<StatisticsHud config={panel(WEATHER_METRICS)} units="imperial" state={makeState(RAINY)} showActivityChip={false} />);
    expect(screen.getByText("71°F")).toBeInTheDocument();
    expect(screen.getByText("10.0 mph")).toBeInTheDocument();
    expect(screen.getByText("0.10 in")).toBeInTheDocument();
  });

  it("renders the condition icon and rotates the wind arrow toward where the wind blows", () => {
    render(<StatisticsHud config={panel(WEATHER_METRICS)} units="metric" state={makeState(RAINY)} showActivityChip={false} />);
    const icon = screen.getByTestId("hud-weather-icon");
    expect(icon).toHaveAttribute("data-condition", "rain");
    expect(icon).toHaveAttribute("data-night", "false");
    expect(screen.getByTestId("hud-wind-arrow").style.transform).toBe("rotate(90deg)");
  });

  it("uses the night variant of an icon", () => {
    const night = { ...RAINY, icon: "clear-night", condition: "Clear" };
    render(<StatisticsHud config={panel(["weather-conditions"])} units="metric" state={makeState(night)} showActivityChip={false} />);
    expect(screen.getByTestId("hud-weather-icon")).toHaveAttribute("data-condition", "clear");
    expect(screen.getByTestId("hud-weather-icon")).toHaveAttribute("data-night", "true");
  });

  it("shows dashes with units when there is no weather for the moment", () => {
    render(<StatisticsHud config={panel(WEATHER_METRICS)} units="metric" state={makeState(null)} showActivityChip={false} />);
    expect(screen.getByText("--°C")).toBeInTheDocument();
    expect(screen.getByText("-- km/h")).toBeInTheDocument();
    expect(screen.getByText("-- mm")).toBeInTheDocument();
    const conditions = document.querySelector('[data-metric="weather-conditions"]') as HTMLElement;
    expect(within(conditions).getByText("--")).toBeInTheDocument();
    expect(screen.queryByTestId("hud-weather-icon")).toBeNull();
    expect(screen.queryByTestId("hud-wind-arrow")).toBeNull();
  });

  it("omits the wind arrow when the direction is missing", () => {
    render(
      <StatisticsHud
        config={panel(["weather-wind"])}
        units="metric"
        state={makeState({ ...RAINY, windDirectionDeg: null })}
        showActivityChip={false}
      />,
    );
    expect(screen.getByText("16.1 km/h")).toBeInTheDocument();
    expect(screen.queryByTestId("hud-wind-arrow")).toBeNull();
  });

  it("draws the Visual Crossing caption below a panel that shows a weather metric", () => {
    render(<StatisticsHud config={panel(["speed", "weather-temperature"])} units="metric" state={makeState(RAINY)} />);
    const caption = screen.getByTestId("hud-weather-caption");
    expect(caption).toHaveTextContent("Weather data: Visual Crossing");
    expect(screen.getByTestId("statistics-hud")).toContainElement(caption);
  });

  it("draws the caption even when the weather value is missing", () => {
    render(<StatisticsHud config={panel(["weather-wind"])} units="metric" state={makeState(null)} />);
    expect(screen.getByTestId("hud-weather-caption")).toBeInTheDocument();
  });

  it("draws no caption without weather metrics", () => {
    render(<StatisticsHud config={panel(["speed", "elevation"])} units="metric" state={makeState(RAINY)} />);
    expect(screen.queryByTestId("hud-weather-caption")).toBeNull();
  });
});

describe("layout with the weather caption", () => {
  function makePoint(lon: number, lat: number, cumDistM: number, elapsedS: number): TimelinePoint {
    return {
      lat,
      lon,
      lonUnwrapped: lon,
      elevM: 1200,
      cumDistM,
      globalDistM: cumDistM,
      speedMps: 6,
      gradePct: 1,
      elapsedS,
      globalElapsedS: elapsedS,
      tsUtcMs: 1_750_000_000_000 + elapsedS * 1000,
      segmentIdx: 0,
    };
  }
  const stage: TimelineStage = {
    id: "stage-layout",
    name: "Layout Stage",
    dayIndex: 1,
    stageOrder: 0,
    activityType: "cycling",
    color: "#38bdf8",
    transition: "none",
    distanceM: 15_000,
    elevationGainM: 200,
    movingSeconds: 1500,
    elapsedSeconds: 1500,
    hasTimestamps: true,
    points: [makePoint(0.4512, 0.2173, 0, 0), makePoint(0.7113, 0.3552, 15_000, 1500)],
  };

  function solveWith(metrics: StatisticMetric[], position: "top" | "bottom") {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.statistics_panels = [panel(metrics, { position })];
    return solveStageLayout({
      stages: [stage],
      spec,
      evaluated: evaluateTimeline([stage], spec, 0.5),
      viewportW: 1920,
      viewportH: 1080,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
    });
  }

  it("adds the caption height to the estimated panel size", () => {
    const plain = estimateStatisticsHudSize(panel(["speed", "elevation"], { scale: 1 }), false, false);
    const withWeather = estimateStatisticsHudSize(
      panel(["speed", "weather-temperature"], { scale: 1 }),
      false,
      false,
    );
    expect(withWeather.height - plain.height).toBeGreaterThanOrEqual(WEATHER_CAPTION_HEIGHT_PX);
  });

  it("scales the reserved caption height with the panel", () => {
    const plain = estimateStatisticsHudSize(panel(["speed", "elevation"], { scale: 2 }), false, false);
    const withWeather = estimateStatisticsHudSize(
      panel(["speed", "weather-temperature"], { scale: 2 }),
      false,
      false,
    );
    expect(withWeather.height - plain.height).toBeGreaterThanOrEqual(WEATHER_CAPTION_HEIGHT_PX * 2);
  });

  it("keeps the caption inside the placed rect and reserves map padding for it", () => {
    const plain = solveWith(["speed", "elevation"], "top");
    const withWeather = solveWith(["speed", "weather-temperature"], "top");
    expect(withWeather.huds[0]!.rect.height).toBeGreaterThan(plain.huds[0]!.rect.height);
    expect(withWeather.fitPadding.top).toBeGreaterThan(plain.fitPadding.top);

    const bottomPlain = solveWith(["speed", "elevation"], "bottom");
    const bottomWeather = solveWith(["speed", "weather-temperature"], "bottom");
    expect(bottomWeather.fitPadding.bottom).toBeGreaterThan(bottomPlain.fitPadding.bottom);
    const rect = bottomWeather.huds[0]!.rect;
    expect(rect.y + rect.height).toBeLessThanOrEqual(1080);
  });
});
