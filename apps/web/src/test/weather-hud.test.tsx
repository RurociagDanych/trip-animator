import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatisticsHud } from "../components/stage/StatisticsHud";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { formatPrecipitation, formatTemperature, formatWindSpeed } from "../lib/geo/format";
import {
  estimateStatisticsHudSize,
  solveStageLayout,
  WEATHER_CAPTION_HEIGHT_PX,
} from "../lib/geo/layout";
import type { EvaluatedTimelineState, TimelinePoint, TimelineStage } from "../lib/geo/timeline";
import { evaluateTimeline } from "../lib/geo/timeline";
import { type EvaluatedWeather, MAX_WEATHER_LABEL_CHARS } from "../lib/geo/weather";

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
    expect(screen.getByText("Rain")).toBeInTheDocument();
    expect(screen.queryByText("Rain, Overcast")).toBeNull();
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

  it("shows the compass point next to the wind speed and labels the arrow as an image", () => {
    render(<StatisticsHud config={panel(["weather-wind"])} units="metric" state={makeState(RAINY)} showActivityChip={false} />);
    expect(screen.getByTestId("hud-wind-compass")).toHaveTextContent("W");
    const arrow = screen.getByTestId("hud-wind-arrow");
    expect(arrow).toHaveAttribute("role", "img");
    expect(arrow).toHaveAttribute("aria-label", "Wind from W");
  });

  it("keeps the wind arrow true to the map when the camera is rotated", () => {
    render(
      <StatisticsHud
        config={panel(["weather-wind"])}
        units="metric"
        state={makeState(RAINY)}
        showActivityChip={false}
        mapBearingDeg={90}
      />,
    );
    expect(screen.getByTestId("hud-wind-arrow").style.transform).toBe("rotate(0deg)");
  });

  it("omits the compass text and arrow when the direction is missing", () => {
    render(
      <StatisticsHud
        config={panel(["weather-wind"])}
        units="metric"
        state={makeState({ ...RAINY, windDirectionDeg: null })}
        showActivityChip={false}
      />,
    );
    expect(screen.queryByTestId("hud-wind-compass")).toBeNull();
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

  it("keeps the caption at least 10 px on screen when the panel is scaled down", () => {
    const { rerender } = render(
      <StatisticsHud config={panel(["weather-temperature"], { scale: 0.5 })} units="metric" state={makeState(RAINY)} />,
    );
    expect(screen.getByTestId("hud-weather-caption").style.fontSize).toBe("20px");
    rerender(<StatisticsHud config={panel(["weather-temperature"], { scale: 2 })} units="metric" state={makeState(RAINY)} />);
    expect(screen.getByTestId("hud-weather-caption").style.fontSize).toBe("10px");
  });

  it("widens the minimum panel width below scale 1 so the caption still fits", () => {
    render(<StatisticsHud config={panel(["weather-temperature"], { scale: 0.5 })} units="metric" state={makeState(RAINY)} />);
    expect(screen.getByTestId("statistics-hud").style.minWidth).toBe("336px");
  });

  it("fills the reserved rect width when a panel with weather is placed", () => {
    render(
      <StatisticsHud
        config={panel(["weather-conditions"])}
        units="metric"
        state={makeState(RAINY)}
        layoutPlacement={{ rect: { x: 10, y: 10, width: 600, height: 80 }, slot: "top-center", scale: 1.5, rows: 1 }}
      />,
    );
    expect(screen.getByTestId("statistics-hud").style.minWidth).toBe("400px");
  });

  it("does not stretch a placed panel without weather metrics", () => {
    render(
      <StatisticsHud
        config={panel(["speed"])}
        units="metric"
        state={makeState(RAINY)}
        layoutPlacement={{ rect: { x: 10, y: 10, width: 600, height: 80 }, slot: "top-center", scale: 1.5, rows: 1 }}
      />,
    );
    expect(screen.getByTestId("statistics-hud").style.minWidth).toBe("");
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

describe("weather metric widths in the estimator", () => {
  const MONO_ADVANCE_EM = 0.6;
  const GAP_PX = 6;
  const TEXT_SIZES = [12, 24, 48, 72];

  function valueFontSize(textSize: number): number {
    return Math.round(textSize * 0.78);
  }

  function longestChars(values: string[]): number {
    return Math.max(...values.map((value) => value.length));
  }

  const TEMPERATURE_CHARS = longestChars([
    formatTemperature(-40, "metric"),
    formatTemperature(60, "imperial"),
    formatTemperature(-40, "imperial"),
  ]);
  const PRECIPITATION_CHARS = longestChars([
    formatPrecipitation(99.9, "metric"),
    formatPrecipitation(99.9, "imperial"),
  ]);
  const WIND_SPEED_CHARS = longestChars([
    formatWindSpeed(199.9, "metric"),
    formatWindSpeed(199.9, "imperial"),
  ]);

  function requiredValueWidth(metric: StatisticMetric, fs: number): number {
    const advance = fs * MONO_ADVANCE_EM;
    switch (metric) {
      case "weather-conditions":
        return MAX_WEATHER_LABEL_CHARS * advance + GAP_PX + fs;
      case "weather-wind":
        return (WIND_SPEED_CHARS + 2) * advance + 2 * GAP_PX + fs;
      case "weather-temperature":
        return TEMPERATURE_CHARS * advance;
      default:
        return PRECIPITATION_CHARS * advance;
    }
  }

  it.each(WEATHER_METRICS)("keeps a rail panel wide enough for the longest %s value", (metric) => {
    for (const textSize of TEXT_SIZES) {
      const size = estimateStatisticsHudSize(
        panel([metric], { position: "right", text_size: textSize, scale: 1 }),
        false,
        false,
        4000,
        null,
        4000,
      );
      expect(size.width).toBeGreaterThanOrEqual(
        Math.ceil(requiredValueWidth(metric, valueFontSize(textSize))) + 28,
      );
    }
  });

  it.each(WEATHER_METRICS)("keeps a top panel wide enough for the longest %s value", (metric) => {
    for (const textSize of TEXT_SIZES) {
      const size = estimateStatisticsHudSize(
        panel([metric], { position: "top", text_size: textSize, scale: 1 }),
        false,
        false,
        4000,
        null,
        4000,
      );
      expect(size.width).toBeGreaterThanOrEqual(
        Math.ceil(requiredValueWidth(metric, valueFontSize(textSize))) + 32,
      );
    }
  });

  it("sums the width of every weather metric in a horizontal panel", () => {
    const fs = valueFontSize(24);
    const size = estimateStatisticsHudSize(
      panel(WEATHER_METRICS, { position: "top", text_size: 24, scale: 1 }),
      false,
      false,
      4000,
      null,
      4000,
    );
    const required = WEATHER_METRICS.reduce((sum, metric) => sum + requiredValueWidth(metric, fs), 0);
    expect(size.width).toBeGreaterThanOrEqual(Math.ceil(required) + 32 + 3 * 20);
  });

  it("places a right rail with weather inside the viewport using the estimate alone", () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.statistics_panels = [panel(WEATHER_METRICS, { position: "right", text_size: 24, scale: 1 })];
    const stage: TimelineStage = {
      id: "stage-rail",
      name: "Rail Stage",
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
      points: [
        {
          lat: 0.2173,
          lon: 0.4512,
          lonUnwrapped: 0.4512,
          elevM: 1200,
          cumDistM: 0,
          globalDistM: 0,
          speedMps: 6,
          gradePct: 1,
          elapsedS: 0,
          globalElapsedS: 0,
          tsUtcMs: 1_750_000_000_000,
          segmentIdx: 0,
        },
        {
          lat: 0.3552,
          lon: 0.7113,
          lonUnwrapped: 0.7113,
          elevM: 1200,
          cumDistM: 15_000,
          globalDistM: 15_000,
          speedMps: 6,
          gradePct: 1,
          elapsedS: 1500,
          globalElapsedS: 1500,
          tsUtcMs: 1_750_001_500_000,
          segmentIdx: 0,
        },
      ],
    };
    const layout = solveStageLayout({
      stages: [stage],
      spec,
      evaluated: evaluateTimeline([stage], spec, 0.5),
      viewportW: 1920,
      viewportH: 1080,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
    });
    const rect = layout.huds[0]!.rect;
    const required = Math.max(
      ...WEATHER_METRICS.map((metric) => requiredValueWidth(metric, valueFontSize(24))),
    );
    expect(rect.width).toBeGreaterThanOrEqual(Math.ceil(required) + 28);
    expect(rect.x + rect.width).toBeLessThanOrEqual(1920);
  });
});
