import { describe, expect, it } from "vitest";
import {
  type ActivityWeatherOut,
  createDefaultRenderSpecV2,
  type WeatherSampleOut,
} from "../lib/api/types";
import {
  formatPrecipitation,
  formatTemperature,
  formatWindSpeed,
} from "../lib/geo/format";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";
import {
  evaluateActivityWeather,
  formatWindDirection,
  resolveWeatherCondition,
  weatherArrowRotationDeg,
} from "../lib/geo/weather";

const HOUR_MS = 3_600_000;
const START_MS = Date.parse("2040-07-01T08:00:00Z");

function sample(hourOffset: number, patch: Partial<WeatherSampleOut> = {}): WeatherSampleOut {
  return {
    hour_utc: new Date(START_MS + hourOffset * HOUR_MS).toISOString(),
    temperature_c: 10,
    wind_speed_kmh: 10,
    wind_direction_deg: 90,
    precipitation_mm: 0,
    condition: "Clear",
    icon: "clear-day",
    provider: "visual-crossing",
    ...patch,
  };
}

function weatherFor(stageId: string, samples: WeatherSampleOut[]): ActivityWeatherOut {
  return {
    project_id: "proj-1",
    stages: [{ stage_id: stageId, state: "ready", skip_reason: null, samples }],
  };
}

function makeStage(
  id = "s-1",
  hours = 4,
  startMs = START_MS,
  realTimestamps = true,
): TimelineStage {
  const points: TimelinePoint[] = [];
  for (let i = 0; i <= hours * 4; i += 1) {
    const elapsedS = i * 900;
    points.push({
      lat: 0.01,
      lon: i * 0.001,
      lonUnwrapped: i * 0.001,
      elevM: 100,
      cumDistM: i * 100,
      globalDistM: i * 100,
      speedMps: 5,
      gradePct: 0,
      elapsedS,
      globalElapsedS: elapsedS,
      tsUtcMs: startMs + elapsedS * 1000,
      segmentIdx: 0,
    });
  }
  return {
    id,
    name: "Fictional Meridian Stage",
    dayIndex: 1,
    stageOrder: 0,
    activityType: "cycling",
    color: "#38bdf8",
    transition: "none",
    distanceM: hours * 400,
    elevationGainM: 0,
    movingSeconds: hours * 3600,
    elapsedSeconds: hours * 3600,
    hasTimestamps: true,
    realTimestamps,
    points,
  };
}

describe("evaluateActivityWeather", () => {
  const weather = weatherFor("s-1", [
    sample(0, { temperature_c: 10, wind_speed_kmh: 20, precipitation_mm: 0, icon: "clear-day" }),
    sample(1, { temperature_c: 20, wind_speed_kmh: 40, precipitation_mm: 2, icon: "rain" }),
    sample(2, { temperature_c: 18, icon: "cloudy" }),
  ]);

  it("interpolates temperature, wind speed and precipitation linearly between hours", () => {
    const result = evaluateActivityWeather(weather, "s-1", START_MS + HOUR_MS / 4);
    expect(result?.temperatureC).toBeCloseTo(12.5);
    expect(result?.windSpeedKmh).toBeCloseTo(25);
    expect(result?.precipitationMm).toBeCloseTo(0.5);
  });

  it("returns the sample values exactly on the hour", () => {
    const result = evaluateActivityWeather(weather, "s-1", START_MS + HOUR_MS);
    expect(result?.temperatureC).toBe(20);
    expect(result?.icon).toBe("rain");
  });

  it("switches the condition at the hour boundary using the sample at or before the moment", () => {
    const before = evaluateActivityWeather(weather, "s-1", START_MS + HOUR_MS - 1);
    const at = evaluateActivityWeather(weather, "s-1", START_MS + HOUR_MS);
    expect(before?.icon).toBe("clear-day");
    expect(before?.condition).toBe("Clear");
    expect(at?.icon).toBe("rain");
  });

  it("interpolates wind direction along the shortest arc across north", () => {
    const wrap = weatherFor("s-1", [
      sample(0, { wind_direction_deg: 350 }),
      sample(1, { wind_direction_deg: 10 }),
    ]);
    expect(evaluateActivityWeather(wrap, "s-1", START_MS + HOUR_MS / 2)?.windDirectionDeg).toBeCloseTo(0);
    const quarter = evaluateActivityWeather(wrap, "s-1", START_MS + HOUR_MS / 4)?.windDirectionDeg;
    expect(quarter).toBeCloseTo(355);
    const back = weatherFor("s-1", [
      sample(0, { wind_direction_deg: 10 }),
      sample(1, { wind_direction_deg: 350 }),
    ]);
    expect(evaluateActivityWeather(back, "s-1", START_MS + HOUR_MS / 4)?.windDirectionDeg).toBeCloseTo(5);
  });

  it("returns null outside the sampled range and without samples", () => {
    expect(evaluateActivityWeather(weather, "s-1", START_MS - 1)).toBeNull();
    expect(evaluateActivityWeather(weather, "s-1", START_MS + 3 * HOUR_MS + 1)).toBeNull();
    expect(evaluateActivityWeather(weather, "other", START_MS)).toBeNull();
    expect(evaluateActivityWeather(weatherFor("s-1", []), "s-1", START_MS)).toBeNull();
    expect(evaluateActivityWeather(null, "s-1", START_MS)).toBeNull();
    expect(evaluateActivityWeather(weather, "s-1", null)).toBeNull();
  });

  it("keeps the last sample's values for up to an hour after its hour", () => {
    const afterLast = evaluateActivityWeather(weather, "s-1", START_MS + 2 * HOUR_MS + HOUR_MS / 2);
    expect(afterLast?.temperatureC).toBe(18);
    expect(afterLast?.icon).toBe("cloudy");
    expect(evaluateActivityWeather(weather, "s-1", START_MS + 3 * HOUR_MS)?.temperatureC).toBe(18);
    expect(evaluateActivityWeather(weather, "s-1", START_MS + 3 * HOUR_MS + 1)).toBeNull();
  });

  it("does not hold the last sample's values after a gap before it", () => {
    const gap = weatherFor("s-1", [sample(0), sample(3)]);
    expect(evaluateActivityWeather(gap, "s-1", START_MS + 3 * HOUR_MS + HOUR_MS / 2)?.temperatureC).toBe(10);
    expect(evaluateActivityWeather(gap, "s-1", START_MS + 2 * HOUR_MS)).toBeNull();
  });

  it("does not interpolate across a missing hour", () => {
    const gap = weatherFor("s-1", [sample(0), sample(3)]);
    expect(evaluateActivityWeather(gap, "s-1", START_MS + HOUR_MS)).toBeNull();
    expect(evaluateActivityWeather(gap, "s-1", START_MS)?.temperatureC).toBe(10);
  });

  it("keeps a metric missing when either surrounding hour lacks it", () => {
    const partial = weatherFor("s-1", [
      sample(0, { temperature_c: null }),
      sample(1, { temperature_c: 20 }),
    ]);
    const result = evaluateActivityWeather(partial, "s-1", START_MS + HOUR_MS / 2);
    expect(result?.temperatureC).toBeNull();
    expect(result?.windSpeedKmh).toBeCloseTo(10);
  });

  it("treats a malformed payload as no weather", () => {
    expect(evaluateActivityWeather({} as ActivityWeatherOut, "s-1", START_MS)).toBeNull();
  });

  it("does not depend on the order of samples", () => {
    const shuffled = weatherFor("s-1", [sample(1, { temperature_c: 20 }), sample(0, { temperature_c: 10 })]);
    expect(evaluateActivityWeather(shuffled, "s-1", START_MS + HOUR_MS / 2)?.temperatureC).toBeCloseTo(15);
  });
});

describe("evaluateTimeline weather", () => {
  const stage = makeStage();
  const spec = createDefaultRenderSpecV2();
  const weather = weatherFor("s-1", [
    sample(0, { temperature_c: 10 }),
    sample(1, { temperature_c: 20 }),
    sample(2, { temperature_c: 30 }),
    sample(3, { temperature_c: 40 }),
    sample(4, { temperature_c: 50 }),
  ]);

  it("exposes the weather at the marker time of the active stage", () => {
    const state = evaluateTimeline([stage], spec, 0.5, { weather });
    expect(state.currentTsUtcMs).not.toBeNull();
    const hours = (state.currentTsUtcMs! - START_MS) / HOUR_MS;
    expect(state.weather?.temperatureC).toBeCloseTo(10 + hours * 10);
  });

  it("is null when no weather is loaded", () => {
    expect(evaluateTimeline([stage], spec, 0.5).weather).toBeNull();
    expect(evaluateTimeline([stage], spec, 0.5, { weather: null }).weather).toBeNull();
  });

  it("is null for an empty timeline", () => {
    expect(evaluateTimeline([], spec, 0.5, { weather }).weather).toBeNull();
  });

  it("is null while the stage only has estimated timestamps", () => {
    const estimated = makeStage("s-1", 4, START_MS, false);
    expect(evaluateTimeline([estimated], spec, 0.5, { weather }).weather).toBeNull();
    expect(evaluateTimeline([{ ...estimated, realTimestamps: undefined }], spec, 0.5, { weather }).weather).toBeNull();
  });

  it("uses each stage's own samples and keeps the previous stage during a transfer", () => {
    const first = makeStage("s-1", 2);
    const second = makeStage("s-2", 2, START_MS + 10 * HOUR_MS);
    const twoStages: ActivityWeatherOut = {
      project_id: "proj-1",
      stages: [
        {
          stage_id: "s-1",
          state: "ready",
          skip_reason: null,
          samples: [sample(0, { temperature_c: 10 }), sample(1, { temperature_c: 20 }), sample(2, { temperature_c: 30 })],
        },
        {
          stage_id: "s-2",
          state: "ready",
          skip_reason: null,
          samples: [
            sample(10, { temperature_c: 100 }),
            sample(11, { temperature_c: 110 }),
            sample(12, { temperature_c: 120 }),
          ],
        },
      ],
    };
    const seen = new Set<string>();
    for (let step = 0; step <= 100; step += 1) {
      const state = evaluateTimeline([first, second], spec, step / 100, { weather: twoStages });
      const id = state.activeStage?.id ?? "none";
      const temperature = state.weather?.temperatureC ?? null;
      if (temperature !== null) {
        seen.add(id);
        if (id === "s-1") {
          expect(temperature).toBeGreaterThanOrEqual(10);
          expect(temperature).toBeLessThanOrEqual(30);
        } else {
          expect(temperature).toBeGreaterThanOrEqual(100);
          expect(temperature).toBeLessThanOrEqual(120);
        }
      }
    }
    expect(seen).toEqual(new Set(["s-1", "s-2"]));
    expect(evaluateTimeline([first, second], spec, 1, { weather: twoStages }).weather?.temperatureC).toBe(120);
  });

  it("follows the recorded clock across a segment gap inside a stage", () => {
    const hours = [0, 0.5, 1, 5, 5.5, 6];
    const points: TimelinePoint[] = hours.map((hour, i) => ({
      lat: 0.01,
      lon: i * 0.001,
      lonUnwrapped: i * 0.001,
      elevM: 100,
      cumDistM: i * 100,
      globalDistM: i * 100,
      speedMps: 5,
      gradePct: 0,
      elapsedS: hour * 3600,
      globalElapsedS: hour * 3600,
      tsUtcMs: START_MS + hour * HOUR_MS,
      segmentIdx: i < 3 ? 0 : 1,
    }));
    const gapStage: TimelineStage = { ...makeStage("s-1", 6), points };
    const hourly = weatherFor(
      "s-1",
      [0, 1, 2, 3, 4, 5, 6].map((h) => sample(h, { temperature_c: h * 10 })),
    );
    expect(evaluateTimeline([gapStage], spec, 1, { weather: hourly }).weather?.temperatureC).toBe(60);
    expect(evaluateTimeline([gapStage], spec, 0, { weather: hourly }).weather?.temperatureC).toBe(0);
  });
});

describe("weather formatting", () => {
  it("formats temperature in Celsius and Fahrenheit", () => {
    expect(formatTemperature(21.4, "metric")).toBe("21°C");
    expect(formatTemperature(0, "imperial")).toBe("32°F");
    expect(formatTemperature(-5, "imperial")).toBe("23°F");
  });

  it("formats wind speed in km/h and mph", () => {
    expect(formatWindSpeed(18, "metric")).toBe("18.0 km/h");
    expect(formatWindSpeed(16.09344, "imperial")).toBe("10.0 mph");
  });

  it("formats precipitation in mm and inches", () => {
    expect(formatPrecipitation(2.54, "metric")).toBe("2.5 mm");
    expect(formatPrecipitation(2.54, "imperial")).toBe("0.10 in");
  });

  it("renders missing values as dashes with the unit", () => {
    expect(formatTemperature(null, "metric")).toBe("--°C");
    expect(formatTemperature(undefined, "imperial")).toBe("--°F");
    expect(formatWindSpeed(null, "metric")).toBe("-- km/h");
    expect(formatWindSpeed(Number.NaN, "imperial")).toBe("-- mph");
    expect(formatPrecipitation(null, "metric")).toBe("-- mm");
    expect(formatPrecipitation(null, "imperial")).toBe("-- in");
  });
});

describe("weather conditions", () => {
  it.each([
    ["clear-day", "clear", false],
    ["clear-night", "clear", true],
    ["partly-cloudy-day", "partly-cloudy", false],
    ["partly-cloudy-night", "partly-cloudy", true],
    ["cloudy", "cloudy", false],
    ["rain", "rain", false],
    ["showers-day", "rain", false],
    ["showers-night", "rain", true],
    ["thunder-rain", "rain", false],
    ["thunder-showers-night", "rain", true],
    ["snow", "snow", false],
    ["snow-showers-day", "snow", false],
    ["fog", "fog", false],
    ["wind", "wind", false],
  ] as const)("maps %s to %s (night %s)", (icon, kind, night) => {
    expect(resolveWeatherCondition(icon)).toMatchObject({ kind, night });
  });

  it("maps unknown or missing icons to cloudy", () => {
    expect(resolveWeatherCondition("hail-of-frogs").kind).toBe("cloudy");
    expect(resolveWeatherCondition(null).kind).toBe("cloudy");
  });

  it.each([
    ["clear-night", "Clear"],
    ["partly-cloudy-day", "Partly cloudy"],
    ["cloudy", "Cloudy"],
    ["thunder-showers-day", "Rain"],
    ["snow-showers-night", "Snow"],
    ["fog", "Fog"],
    ["wind", "Windy"],
    ["unknown-icon", "Cloudy"],
  ])("labels %s with the fixed text %s, never the provider text", (icon, label) => {
    expect(resolveWeatherCondition(icon).label).toBe(label);
  });

  it("points the wind arrow where the wind blows", () => {
    expect(weatherArrowRotationDeg(0)).toBe(180);
    expect(weatherArrowRotationDeg(270)).toBe(90);
  });

  it("rotates the wind arrow against the map bearing so it matches the rotated map", () => {
    expect(weatherArrowRotationDeg(0, 90)).toBe(90);
    expect(weatherArrowRotationDeg(270, 90)).toBe(0);
    expect(weatherArrowRotationDeg(90, -90)).toBe(0);
    expect(weatherArrowRotationDeg(10, 0)).toBe(190);
  });

  it("names the compass point of the wind direction", () => {
    expect(formatWindDirection(null)).toBeNull();
    expect(formatWindDirection(90)).toBe("E");
    expect(formatWindDirection(350)).toBe("N");
  });
});
