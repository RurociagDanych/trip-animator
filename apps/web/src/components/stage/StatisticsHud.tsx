import {
  ArrowUp,
  Cloud,
  CloudFog,
  CloudMoon,
  CloudRain,
  CloudSnow,
  CloudSun,
  Moon,
  Sun,
  Wind,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import {
  type StatisticMetric,
  type StatisticsPanelConfig,
  type UnitsMode,
  panelUsesWeatherMetric,
} from "../../lib/api/types";
import {
  formatDateInTimeZone,
  formatDistance,
  formatElapsedTime,
  formatElevation,
  formatGrade,
  formatHeartRate,
  formatPower,
  formatPrecipitation,
  formatSpeed,
  formatTemperature,
  formatTimeInTimeZone,
  formatVam,
  formatWindSpeed,
  hexToRgbaCss,
} from "../../lib/geo/format";
import {
  type HudRowCount,
  type HudSlotId,
  type Rect,
  elevationChartBoxSize,
  panelDrawsElevationChart,
  splitMetricsIntoTwoRows,
  weatherCaptionFontPx,
  weatherCaptionHeightUnscaledPx,
  weatherCaptionMinWidthUnscaledPx,
  weatherCaptionUnit,
} from "../../lib/geo/layout";
import type { ElevationProfile } from "../../lib/geo/elevation-profile";
import type { EvaluatedTimelineState } from "../../lib/geo/timeline";
import {
  formatWindDirection,
  resolveWeatherCondition,
  type WeatherConditionKind,
  weatherArrowRotationDeg,
} from "../../lib/geo/weather";
import { ActivityIcon, getActivityIconMeta } from "../icons";
import { ElevationChart } from "./ElevationChart";

export interface StatisticsHudLayoutPlacement {
  rect: Rect;
  slot: HudSlotId;
  scale: number;
  rows: HudRowCount;
}

export interface StatisticsHudProps {
  config: StatisticsPanelConfig;
  units: UnitsMode;
  state: EvaluatedTimelineState;
  showActivityChip?: boolean;
  layoutPlacement?: StatisticsHudLayoutPlacement | null;
  /** Map bearing in degrees; the wind arrow is rotated against it. Defaults to north up. */
  mapBearingDeg?: number;
  /** Whole-trip profile for the panel's Elevation Chart; null draws the chart box without a profile. */
  elevationProfile?: ElevationProfile | null;
}

const METRIC_LABELS: Record<StatisticMetric, string> = {
  date: "Date",
  time: "Local time",
  "trip-day": "Trip day",
  "elapsed-time": "Elapsed",
  speed: "Speed",
  elevation: "Elevation",
  "distance-travelled": "Distance",
  "distance-remaining": "Remaining",
  grade: "Grade",
  hr: "Heart rate",
  power: "Power",
  vam: "VAM",
  "weather-temperature": "Temperature",
  "weather-conditions": "Conditions",
  "weather-wind": "Wind",
  "weather-precipitation": "Precipitation",
};

const WEATHER_ICONS: Record<WeatherConditionKind, { day: LucideIcon; night: LucideIcon }> = {
  clear: { day: Sun, night: Moon },
  "partly-cloudy": { day: CloudSun, night: CloudMoon },
  cloudy: { day: Cloud, night: Cloud },
  rain: { day: CloudRain, night: CloudRain },
  snow: { day: CloudSnow, night: CloudSnow },
  fog: { day: CloudFog, night: CloudFog },
  wind: { day: Wind, night: Wind },
};

function renderWeatherValue(
  metric: StatisticMetric,
  state: EvaluatedTimelineState,
  units: UnitsMode,
  iconSize: number,
  mapBearingDeg: number,
): ReactNode {
  const weather = state.weather ?? null;
  switch (metric) {
    case "weather-temperature":
      return formatTemperature(weather?.temperatureC, units);
    case "weather-precipitation":
      return formatPrecipitation(weather?.precipitationMm, units);
    case "weather-conditions": {
      if (!weather) {
        return "--";
      }
      const condition = resolveWeatherCondition(weather.icon);
      const Icon = WEATHER_ICONS[condition.kind][condition.night ? "night" : "day"];
      return (
        <span className="inline-flex items-center gap-1.5">
          <Icon
            data-testid="hud-weather-icon"
            data-condition={condition.kind}
            data-night={String(condition.night)}
            width={iconSize}
            height={iconSize}
            aria-hidden="true"
          />
          <span>{condition.label}</span>
        </span>
      );
    }
    case "weather-wind": {
      const direction = weather?.windDirectionDeg ?? null;
      const compass = formatWindDirection(direction);
      return (
        <span className="inline-flex items-center gap-1.5">
          <span>{formatWindSpeed(weather?.windSpeedKmh, units)}</span>
          {direction !== null && compass !== null ? (
            <>
              <span data-testid="hud-wind-compass">{compass}</span>
              <ArrowUp
                data-testid="hud-wind-arrow"
                role="img"
                width={iconSize}
                height={iconSize}
                style={{
                  transform: `rotate(${weatherArrowRotationDeg(direction, mapBearingDeg)}deg)`,
                }}
                aria-label={`Wind from ${compass}`}
              />
            </>
          ) : null}
        </span>
      );
    }
    default:
      return null;
  }
}

function formatMetricValue(
  metric: StatisticMetric,
  state: EvaluatedTimelineState,
  units: UnitsMode,
  timeZone: string,
  iconSize: number,
  mapBearingDeg: number,
): ReactNode {
  switch (metric) {
    case "date":
      return formatDateInTimeZone(
        state.currentTsUtcMs !== null ? new Date(state.currentTsUtcMs) : null,
        timeZone,
      );
    case "time":
      return formatTimeInTimeZone(
        state.currentTsUtcMs !== null ? new Date(state.currentTsUtcMs) : null,
        timeZone,
      );
    case "trip-day":
      return `Day ${state.activeStage?.dayIndex ?? 1}`;
    case "elapsed-time":
      return formatElapsedTime(state.elapsedSeconds);
    case "speed":
      return formatSpeed(state.speedMps, units);
    case "elevation":
      return formatElevation(state.elevM, units);
    case "distance-travelled":
      return formatDistance(state.distanceTravelledM, units);
    case "distance-remaining":
      return formatDistance(state.distanceRemainingM, units);
    case "grade":
      return formatGrade(state.gradePct);
    case "hr":
      return formatHeartRate(state.hrBpm);
    case "power":
      return formatPower(state.watts);
    case "vam":
      return formatVam(state.vamMPerH, units);
    case "weather-temperature":
    case "weather-conditions":
    case "weather-wind":
    case "weather-precipitation":
      return renderWeatherValue(metric, state, units, iconSize, mapBearingDeg);
  }
}

export function StatisticsHud({
  config,
  units,
  state,
  showActivityChip = true,
  layoutPlacement = null,
  mapBearingDeg = 0,
  elevationProfile = null,
}: StatisticsHudProps) {
  const effectivePosition = layoutPlacement
    ? layoutPlacement.slot.startsWith("left")
      ? "left"
      : layoutPlacement.slot.startsWith("right")
        ? "right"
        : layoutPlacement.slot.startsWith("bottom")
          ? "bottom"
          : "top"
    : config.position;
  const isHorizontal = effectivePosition === "top" || effectivePosition === "bottom";
  const chartBox = isHorizontal && panelDrawsElevationChart(config) ? elevationChartBoxSize(config) : null;

  if (!config.enabled || config.metrics.length === 0) {
    return null;
  }

  const positionClasses: Record<StatisticsPanelConfig["position"], string> = {
    top: "top-3 left-1/2 -translate-x-1/2",
    bottom: "bottom-3 left-1/2 -translate-x-1/2",
    left: "left-3 top-1/2 -translate-y-1/2",
    right: "right-3 top-1/2 -translate-y-1/2",
  };

  const baseScale = layoutPlacement ? layoutPlacement.scale : config.scale;
  const valueFontSize = Math.round(config.text_size * 0.78);
  const labelFontSize = Math.max(9, Math.round(valueFontSize * 0.56));
  const showWeatherCaption = panelUsesWeatherMetric(config);
  const captionUnit = weatherCaptionUnit(baseScale);
  const activeActivity = state.activeStage ? getActivityIconMeta(state.activeStage.activityType) : null;

  const captionMinWidthPx = weatherCaptionMinWidthUnscaledPx(baseScale);
  // A placed weather panel fills the width the estimator reserved for its longest values,
  // so it stays centred in its slot instead of shrinking around a short label.
  const weatherStyle: React.CSSProperties = showWeatherCaption
    ? {
        minWidth: `${
          layoutPlacement
            ? Math.max(captionMinWidthPx, layoutPlacement.rect.width / baseScale)
            : captionMinWidthPx
        }px`,
      }
    : {};
  // A panel with a chart is fixed to the placed rect so the chart and the metrics share the
  // width the solver reserved. The rect also holds the weather caption slot below the box.
  const chartPlacementSize: React.CSSProperties =
    chartBox && layoutPlacement
      ? {
          width: `${layoutPlacement.rect.width / baseScale}px`,
          height: `${
            layoutPlacement.rect.height / baseScale -
            (showWeatherCaption ? weatherCaptionHeightUnscaledPx(baseScale) : 0)
          }px`,
        }
      : {};
  // A centre slot reserves a rect wider than a shrink-wrapped panel, so the box is centred on it.
  const slotCentre = layoutPlacement
    ? layoutPlacement.slot === "top-center" || layoutPlacement.slot === "bottom-center"
      ? ({ axis: "x", left: layoutPlacement.rect.x + layoutPlacement.rect.width / 2, top: layoutPlacement.rect.y } as const)
      : layoutPlacement.slot === "left-center" || layoutPlacement.slot === "right-center"
        ? ({ axis: "y", left: layoutPlacement.rect.x, top: layoutPlacement.rect.y + layoutPlacement.rect.height / 2 } as const)
        : null
    : null;
  const placementStyle: React.CSSProperties = layoutPlacement
    ? {
        ...weatherStyle,
        ...chartPlacementSize,
        left: `${slotCentre?.left ?? layoutPlacement.rect.x}px`,
        top: `${slotCentre?.top ?? layoutPlacement.rect.y}px`,
        backgroundColor: hexToRgbaCss(config.background_color, config.background_opacity),
        color: config.text_color,
        transform:
          slotCentre?.axis === "x"
            ? `translateX(-50%) scale(${baseScale})`
            : slotCentre?.axis === "y"
              ? `translateY(-50%) scale(${baseScale})`
              : `scale(${baseScale})`,
        transformOrigin:
          slotCentre?.axis === "x" ? "top center" : slotCentre?.axis === "y" ? "center left" : "top left",
      }
    : {
        ...weatherStyle,
        backgroundColor: hexToRgbaCss(config.background_color, config.background_opacity),
        color: config.text_color,
        transform:
          config.position === "top" || config.position === "bottom"
            ? `translateX(-50%) scale(${baseScale})`
            : `translateY(-50%) scale(${baseScale})`,
        transformOrigin:
          config.position === "top"
            ? "top center"
            : config.position === "bottom"
              ? "bottom center"
              : config.position === "left"
                ? "center left"
                : "center right",
      };

  const activityChip: ReactNode = showActivityChip && activeActivity && state.activeStage ? (
          <div
            data-testid="hud-activity-chip"
            className="inline-flex items-center gap-1.5 self-start rounded-full border border-white/20 bg-black/25 px-2.5 py-1 leading-none"
          >
            <ActivityIcon
              type={state.activeStage.activityType}
              size={Math.max(13, Math.round(labelFontSize * 1.25))}
              accentColor={state.activeStage.color || activeActivity.accentColor}
              duotoneOpacity={0.28}
            />
            <span
              className="font-semibold tracking-tight whitespace-nowrap"
              style={{ fontSize: `${Math.max(10, labelFontSize)}px` }}
            >
              {activeActivity.shortLabel}
            </span>
          </div>
        ) : null;

  const renderMetric = (metric: StatisticMetric) => (
    <div key={metric} data-metric={metric} className="flex flex-col leading-tight">
      <span className="opacity-70" style={{ fontSize: `${labelFontSize}px` }}>
        {METRIC_LABELS[metric]}
      </span>
      <span
        className="tabular-telemetry font-semibold tracking-tight whitespace-nowrap"
        style={{ fontSize: `${valueFontSize}px` }}
      >
        {formatMetricValue(metric, state, units, config.time_zone, valueFontSize, mapBearingDeg)}
      </span>
    </div>
  );

  const metricRows: StatisticMetric[][] =
    layoutPlacement?.rows === 2 ? splitMetricsIntoTwoRows(config.metrics) : [config.metrics];

  const metricsBlock = (
    <div
      className={
        !isHorizontal
          ? "flex flex-col gap-2.5 px-3.5 py-3 min-w-[132px]"
          : layoutPlacement
            ? "flex flex-col gap-y-1.5 px-4 py-2.5"
            : "flex flex-wrap items-center gap-x-5 gap-y-1.5 px-4 py-2.5"
      }
    >
      {isHorizontal && layoutPlacement ? (
        metricRows.map((rowMetrics, rowIndex) => (
          <div key={rowIndex} data-hud-row={rowIndex} className="flex items-center gap-x-5">
            {rowIndex === 0 ? activityChip : null}
            {rowMetrics.map(renderMetric)}
          </div>
        ))
      ) : (
        <>
          {activityChip}
          {config.metrics.map(renderMetric)}
        </>
      )}
    </div>
  );
  const chart = chartBox ? (
    <ElevationChart
      profile={elevationProfile}
      units={units}
      scale={config.elevation_chart_scale}
      box={chartBox}
    />
  ) : null;

  return (
    <div
      data-testid="statistics-hud"
      data-hud-position={config.position}
      data-hud-slot={layoutPlacement?.slot ?? config.position}
      data-hud-chart={chartBox ? config.elevation_chart_side : undefined}
      className={`pointer-events-none absolute z-20 rounded-lg border border-white/15 shadow-xl backdrop-blur-md ${
        layoutPlacement ? "" : positionClasses[config.position]
      }${chartBox ? " flex items-center" : ""}`}
      style={placementStyle}
    >
      {chartBox ? (
        <>
          {config.elevation_chart_side === "left" ? chart : null}
          <div className="flex min-w-0 flex-1 justify-center">{metricsBlock}</div>
          {config.elevation_chart_side === "left" ? null : chart}
        </>
      ) : (
        metricsBlock
      )}
      {showWeatherCaption ? (
        <div
          data-testid="hud-weather-caption"
          className="absolute left-0 top-full inline-flex items-center whitespace-nowrap rounded bg-black/45 px-1.5 leading-none text-white/90"
          style={{
            marginTop: `${2 * captionUnit}px`,
            height: `${16 * captionUnit}px`,
            fontSize: `${weatherCaptionFontPx(baseScale)}px`,
          }}
        >
          Weather data: Visual Crossing
        </div>
      ) : null}
    </div>
  );
}
