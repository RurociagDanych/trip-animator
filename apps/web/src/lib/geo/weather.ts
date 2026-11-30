import type { ActivityWeatherOut, WeatherSampleOut } from "../api/types";

const HOUR_MS = 3_600_000;

export interface EvaluatedWeather {
  temperatureC: number | null;
  windSpeedKmh: number | null;
  windDirectionDeg: number | null;
  precipitationMm: number | null;
  condition: string | null;
  icon: string | null;
}

interface IndexedStageWeather {
  hoursMs: Float64Array;
  samples: readonly WeatherSampleOut[];
}

/**
 * Parsed and sorted samples per stage. Keyed by the weather object so the 60 Hz timeline
 * evaluation never re-parses timestamps; a reloaded Activity Weather is a new object.
 */
const indexCache = new WeakMap<ActivityWeatherOut, Map<string, IndexedStageWeather>>();

function indexWeather(weather: ActivityWeatherOut): Map<string, IndexedStageWeather> {
  const cached = indexCache.get(weather);
  if (cached) {
    return cached;
  }
  const byStage = new Map<string, IndexedStageWeather>();
  for (const stage of Array.isArray(weather.stages) ? weather.stages : []) {
    const parsed = stage.samples
      .map((sample) => ({ sample, ms: Date.parse(sample.hour_utc) }))
      .filter((entry) => Number.isFinite(entry.ms))
      .sort((a, b) => a.ms - b.ms);
    if (parsed.length === 0) {
      continue;
    }
    byStage.set(stage.stage_id, {
      hoursMs: Float64Array.from(parsed, (entry) => entry.ms),
      samples: parsed.map((entry) => entry.sample),
    });
  }
  indexCache.set(weather, byStage);
  return byStage;
}

function evaluatedFromSample(sample: WeatherSampleOut): EvaluatedWeather {
  return {
    temperatureC: sample.temperature_c,
    windSpeedKmh: sample.wind_speed_kmh,
    windDirectionDeg: sample.wind_direction_deg,
    precipitationMm: sample.precipitation_mm,
    condition: sample.condition,
    icon: sample.icon,
  };
}

function lerpNullable(a: number | null, b: number | null, t: number): number | null {
  if (a === null || b === null) {
    return null;
  }
  return a + (b - a) * t;
}

function lerpDirectionDeg(a: number | null, b: number | null, t: number): number | null {
  if (a === null || b === null) {
    return null;
  }
  const delta = ((((b - a) % 360) + 540) % 360) - 180;
  return (((a + delta * t) % 360) + 360) % 360;
}

function lastIndexAtOrBefore(hoursMs: Float64Array, ts: number): number {
  let lo = 0;
  let hi = hoursMs.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (hoursMs[mid]! <= ts) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found;
}

/**
 * Weather at one moment of one stage from its hourly samples.
 *
 * Numeric values are interpolated between the surrounding hours (wind direction along the
 * shortest arc); condition and icon come from the sample at or before the moment. After the
 * last sample the values of that sample hold for up to one hour, because the end of a stage
 * rarely falls on a full hour. Returns null outside that range, and never interpolates
 * across a missing hour.
 */
export function evaluateActivityWeather(
  weather: ActivityWeatherOut | null | undefined,
  stageId: string,
  tsUtcMs: number | null,
): EvaluatedWeather | null {
  if (!weather || tsUtcMs === null || !Number.isFinite(tsUtcMs)) {
    return null;
  }
  const stage = indexWeather(weather).get(stageId);
  if (!stage) {
    return null;
  }
  const idx = lastIndexAtOrBefore(stage.hoursMs, tsUtcMs);
  if (idx < 0) {
    return null;
  }
  const a = stage.samples[idx]!;
  const aMs = stage.hoursMs[idx]!;
  const nextMs = idx + 1 < stage.hoursMs.length ? stage.hoursMs[idx + 1]! : null;
  const b = nextMs !== null && nextMs - aMs <= HOUR_MS ? stage.samples[idx + 1]! : null;

  if (b === null) {
    const holdsPastLastSample = nextMs === null && tsUtcMs - aMs <= HOUR_MS;
    if (tsUtcMs !== aMs && !holdsPastLastSample) {
      return null;
    }
    return evaluatedFromSample(a);
  }

  const t = Math.min(1, Math.max(0, (tsUtcMs - aMs) / (nextMs! - aMs)));
  if (t === 0) {
    return evaluatedFromSample(a);
  }
  return {
    temperatureC: lerpNullable(a.temperature_c, b.temperature_c, t),
    windSpeedKmh: lerpNullable(a.wind_speed_kmh, b.wind_speed_kmh, t),
    windDirectionDeg: lerpDirectionDeg(a.wind_direction_deg, b.wind_direction_deg, t),
    precipitationMm: lerpNullable(a.precipitation_mm, b.precipitation_mm, t),
    condition: a.condition,
    icon: a.icon,
  };
}

export type WeatherConditionKind =
  | "clear"
  | "partly-cloudy"
  | "cloudy"
  | "rain"
  | "snow"
  | "fog"
  | "wind";

export interface WeatherCondition {
  kind: WeatherConditionKind;
  night: boolean;
  label: string;
}

const KIND_LABELS: Record<WeatherConditionKind, string> = {
  clear: "Clear",
  "partly-cloudy": "Partly cloudy",
  cloudy: "Cloudy",
  rain: "Rain",
  snow: "Snow",
  fog: "Fog",
  wind: "Windy",
};

function kindFromIcon(icon: string): WeatherConditionKind {
  if (icon.startsWith("clear")) return "clear";
  if (icon.startsWith("partly-cloudy")) return "partly-cloudy";
  if (icon.startsWith("snow")) return "snow";
  if (icon.startsWith("rain") || icon.startsWith("showers") || icon.startsWith("thunder")) {
    return "rain";
  }
  if (icon === "fog") return "fog";
  if (icon === "wind") return "wind";
  return "cloudy";
}

/**
 * Maps a Visual Crossing icon string to the fixed icon set; unknown values become cloudy.
 * The label comes from the closed set of kinds, never from the provider's free text, so
 * its width is bounded.
 */
export function resolveWeatherCondition(icon: string | null | undefined): WeatherCondition {
  const normalized = (icon ?? "").trim().toLowerCase();
  const kind = kindFromIcon(normalized);
  return {
    kind,
    night: kind !== "cloudy" && normalized.endsWith("-night"),
    label: KIND_LABELS[kind],
  };
}

/** Longest fixed condition label, used to size the weather metric in the layout estimator. */
export const MAX_WEATHER_LABEL_CHARS = Math.max(
  ...Object.values(KIND_LABELS).map((label) => label.length),
);

/**
 * Screen rotation in degrees of the wind arrow. Wind direction is where the wind comes
 * from and the arrow points where it blows; the map bearing is subtracted so the arrow
 * stays true to the map when the camera rotates (0 keeps north up).
 */
export function weatherArrowRotationDeg(windDirectionDeg: number, mapBearingDeg = 0): number {
  return (((windDirectionDeg + 180 - mapBearingDeg) % 360) + 360) % 360;
}

const COMPASS_POINTS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"] as const;

/** Eight-point compass name ("N", "SW") of a wind direction in degrees, or null when unknown. */
export function formatWindDirection(windDirectionDeg: number | null | undefined): string | null {
  if (windDirectionDeg === null || windDirectionDeg === undefined || !Number.isFinite(windDirectionDeg)) {
    return null;
  }
  const index = Math.round((((windDirectionDeg % 360) + 360) % 360) / 45) % 8;
  return COMPASS_POINTS[index]!;
}
