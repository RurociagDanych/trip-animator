/** Overlay, HUD and credit size estimators for the stage layout. */
import {
  type ColorByMode,
  type PhotoCardStyle,
  type StatisticMetric,
  type StatisticsPanelConfig,
  panelUsesWeatherMetric,
} from "../../api/types";
import {
  type ColorLegendStop,
} from "../timeline";
import {
  formatMapAttributionCredits,
} from "../map-attribution";
import {
  MAX_WEATHER_LABEL_CHARS,
} from "../weather";
import {
  EDGE_MARGIN,
  MAP_CREDIT_CHAR_WIDTH_PX,
  MAP_CREDIT_LINE_HEIGHT_PX,
  MAP_CREDIT_PADDING_X_PX,
  MAP_CREDIT_PADDING_Y_PX,
  MAP_CREDIT_SAFETY_PX,
  MAP_CREDIT_WRAP_SLACK_PX,
} from "./constants";
import {
  roundToStep,
} from "./geometry";
import {
  type HudRowCount,
  type Rect,
  type ViewportPadding,
} from "./types";

export const WEATHER_CAPTION_HEIGHT_PX = 18;
export const WEATHER_CAPTION_MIN_WIDTH_PX = 168;
const WEATHER_CAPTION_FONT_PX = 10;

function captionScaleDivisor(scale: number): number {
  return Math.min(1, Math.max(0.01, scale));
}

export function weatherCaptionUnit(scale: number): number {
  return 1 / captionScaleDivisor(scale);
}

export function weatherCaptionFontPx(scale: number): number {
  return WEATHER_CAPTION_FONT_PX / captionScaleDivisor(scale);
}

export function weatherCaptionHeightUnscaledPx(scale: number): number {
  return WEATHER_CAPTION_HEIGHT_PX / captionScaleDivisor(scale);
}

export function weatherCaptionMinWidthUnscaledPx(scale: number): number {
  return WEATHER_CAPTION_MIN_WIDTH_PX / captionScaleDivisor(scale);
}

const MONO_ADVANCE_EM = 0.6;
const WEATHER_GAP_PX = 6;
const WEATHER_TEMPERATURE_CHARS = 5;
const WEATHER_PRECIPITATION_CHARS = 7;
const WEATHER_WIND_SPEED_CHARS = 10;
const WEATHER_COMPASS_CHARS = 2;

export function estimateWeatherMetricWidth(
  metric: StatisticMetric,
  valueFontSize: number,
  advanceEm = MONO_ADVANCE_EM,
): number | null {
  const advance = valueFontSize * advanceEm;
  switch (metric) {
    case "weather-temperature":
      return Math.ceil(WEATHER_TEMPERATURE_CHARS * advance);
    case "weather-precipitation":
      return Math.ceil(WEATHER_PRECIPITATION_CHARS * advance);
    case "weather-conditions":
      return Math.ceil(MAX_WEATHER_LABEL_CHARS * advance + WEATHER_GAP_PX + valueFontSize);
    case "weather-wind":
      return Math.ceil(
        (WEATHER_WIND_SPEED_CHARS + WEATHER_COMPASS_CHARS) * advance + 2 * WEATHER_GAP_PX + valueFontSize,
      );
    default:
      return null;
  }
}

export const NARROW_FRAME_HUD_SCALE = 1.6;

const METRIC_VALUE_CHARS: Partial<Record<StatisticMetric, number>> = {
  date: 12,
  time: 8,
  "trip-day": 7,
  "elapsed-time": 9,
  speed: 10,
  elevation: 8,
  "distance-travelled": 9,
  "distance-remaining": 9,
  grade: 6,
  hr: 7,
  power: 6,
  vam: 9,
};

const METRIC_LABEL_EM: Record<StatisticMetric, number> = {
  date: 2.22,
  time: 4.81,
  "trip-day": 3.74,
  "elapsed-time": 3.65,
  speed: 2.91,
  elevation: 4.28,
  "distance-travelled": 4.06,
  "distance-remaining": 5.06,
  grade: 2.87,
  hr: 4.79,
  power: 2.96,
  vam: 2.11,
  "weather-temperature": 6.06,
  "weather-conditions": 5.06,
  "weather-wind": 2.43,
  "weather-precipitation": 5.94,
};

const HUD_VALUE_ADVANCE_EM = 0.576;
const ACTIVITY_CHIP_LABEL_EM = 5.59;
const ACTIVITY_CHIP_FRAME_PX = 28;
const HUD_TEXT_SAFETY = 1.05;

function hudLabelFontSize(valueFontSize: number): number {
  return Math.max(9, Math.round(valueFontSize * 0.56));
}

function metricCellDrawnWidth(metric: StatisticMetric, textSize: number): number {
  const valueFontSize = Math.round(textSize * 0.78);
  const valueWidth =
    estimateWeatherMetricWidth(metric, valueFontSize, HUD_VALUE_ADVANCE_EM) ??
    (METRIC_VALUE_CHARS[metric] ?? 0) * valueFontSize * HUD_VALUE_ADVANCE_EM;
  return Math.max(valueWidth, METRIC_LABEL_EM[metric] * hudLabelFontSize(valueFontSize));
}

function activityChipDrawnWidth(textSize: number): number {
  const labelFontSize = hudLabelFontSize(Math.round(textSize * 0.78));
  const iconSize = Math.max(13, Math.round(labelFontSize * 1.25));
  return ACTIVITY_CHIP_FRAME_PX + iconSize + ACTIVITY_CHIP_LABEL_EM * Math.max(10, labelFontSize);
}

export function estimateMetricCellWidth(metric: StatisticMetric, textSize: number): number {
  return Math.ceil(metricCellDrawnWidth(metric, textSize) * HUD_TEXT_SAFETY);
}

export function estimateActivityChipWidth(textSize: number): number {
  return Math.ceil(activityChipDrawnWidth(textSize) * HUD_TEXT_SAFETY);
}

export function hudFrameScaleFactor(frameW: number, frameH: number): number {
  return frameH >= frameW ? NARROW_FRAME_HUD_SCALE : 1;
}

export function scaleViewportPadding(padding: ViewportPadding, scale: number): ViewportPadding {
  if (scale === 1) return padding;
  return {
    top: padding.top * scale,
    bottom: padding.bottom * scale,
    left: padding.left * scale,
    right: padding.right * scale,
  };
}

export function splitMetricsIntoTwoRows<T>(metrics: readonly T[]): [T[], T[]] {
  const firstRowCount = Math.ceil(metrics.length / 2);
  return [metrics.slice(0, firstRowCount), metrics.slice(firstRowCount)];
}

const MIN_HUD_SCALE = 0.35;

export const ELEVATION_CHART_WIDTH_PX = 236;
export const ELEVATION_CHART_HEIGHT_PX = 84;
const PANEL_BORDER_PX = 2;

export function hudShrinkCaps(scale: number): number[] {
  const caps: number[] = [];
  for (let cap = Math.round(scale * 90) / 100; cap >= MIN_HUD_SCALE; cap = Math.round(cap * 90) / 100) {
    caps.push(cap);
  }
  return caps;
}

export function panelDrawsElevationChart(config: StatisticsPanelConfig): boolean {
  return config.elevation_chart && (config.position === "top" || config.position === "bottom");
}

export function elevationChartBoxSize(config: StatisticsPanelConfig): { width: number; height: number } {
  return scaleOverlaySize(
    { width: ELEVATION_CHART_WIDTH_PX, height: ELEVATION_CHART_HEIGHT_PX },
    config.elevation_chart_scale,
  );
}

export function estimateStatisticsHudSize(
  config: StatisticsPanelConfig,
  hasActivityChip: boolean,
  viewportW = 1920,
  viewportH = 1080,
  maxScale = Infinity,
): { width: number; height: number; scale: number; rows: HudRowCount } {
  const baseScale = Math.min(config.scale * hudFrameScaleFactor(viewportW, viewportH), maxScale);
  const valueFontSize = Math.round(config.text_size * 0.78);
  const labelFontSize = hudLabelFontSize(valueFontSize);
  const isHorizontal = config.position === "top" || config.position === "bottom";

  let unscaledW: number;
  let unscaledH: number;
  let rows: HudRowCount = 1;
  const chart = panelDrawsElevationChart(config) ? elevationChartBoxSize(config) : null;

  if (isHorizontal) {
    const metricWidth = Math.max(66, Math.round(valueFontSize * 4.4));
    const gaps = (metrics: readonly StatisticMetric[]): number => Math.max(0, metrics.length - 1) * 20;
    const flatRowWidth = (metrics: readonly StatisticMetric[], withChip: boolean): number =>
      32 +
      (withChip ? 88 + 20 : 0) +
      metrics.reduce(
        (sum, metric) => sum + Math.max(metricWidth, estimateWeatherMetricWidth(metric, valueFontSize) ?? 0),
        0,
      ) +
      gaps(metrics);
    const textRowWidth = (
      metrics: readonly StatisticMetric[],
      withChip: boolean,
      cellWidth: (metric: StatisticMetric, textSize: number) => number,
      chipWidth: (textSize: number) => number,
    ): number =>
      32 +
      (withChip ? chipWidth(config.text_size) + 20 : 0) +
      metrics.reduce((sum, metric) => sum + cellWidth(metric, config.text_size), 0) +
      gaps(metrics);
    const rowWidth = (metrics: readonly StatisticMetric[], withChip: boolean): number => {
      const flat = flatRowWidth(metrics, withChip);
      if (chart) {
        return Math.max(flat, textRowWidth(metrics, withChip, estimateMetricCellWidth, estimateActivityChipWidth));
      }
      const measured = textRowWidth(metrics, withChip, metricCellDrawnWidth, activityChipDrawnWidth);
      return measured * baseScale <= roundToStep(flat * baseScale, 4) ? flat : Math.ceil(measured);
    };
    const maxUnscaledW = Math.max(220, (viewportW - EDGE_MARGIN * 2) / Math.max(0.4, baseScale));
    const chartW = chart ? chart.width + PANEL_BORDER_PX : 0;
    const singleRowW = rowWidth(config.metrics, hasActivityChip) + chartW;
    if (singleRowW <= maxUnscaledW || config.metrics.length < 2) {
      unscaledW = singleRowW;
    } else {
      const [firstRow, secondRow] = splitMetricsIntoTwoRows(config.metrics);
      rows = 2;
      unscaledW = Math.max(rowWidth(firstRow, hasActivityChip), rowWidth(secondRow, false)) + chartW;
    }
    const rowH = Math.ceil(labelFontSize * 1.25) + Math.ceil(valueFontSize * 1.25) + 4;
    unscaledH = 22 + rows * rowH + Math.max(0, rows - 1) * 6;
    if (chart) unscaledH = Math.max(unscaledH, chart.height + PANEL_BORDER_PX);
  } else {
    const metricWidth = config.metrics.reduce(
      (widest, metric) => Math.max(widest, estimateWeatherMetricWidth(metric, valueFontSize) ?? 0),
      Math.max(104, Math.round(valueFontSize * 4.6)),
    );
    unscaledW = Math.max(132, metricWidth + 28);
    const chipH = hasActivityChip ? 26 : 0;
    const rowH = Math.ceil(labelFontSize * 1.25) + Math.ceil(valueFontSize * 1.25);
    unscaledH = 26 + chipH + (hasActivityChip ? 10 : 0) + config.metrics.length * rowH + Math.max(0, config.metrics.length - 1) * 10;
  }

  const hasWeather = panelUsesWeatherMetric(config);
  if (hasWeather) {
    unscaledW = Math.max(unscaledW, weatherCaptionMinWidthUnscaledPx(baseScale));
  }

  const maxAllowedW = Math.max(160, viewportW - EDGE_MARGIN * 2);
  const maxAllowedH = Math.max(120, viewportH - EDGE_MARGIN * 2);
  const fitScaleW = maxAllowedW / Math.max(1, unscaledW);
  const fitScaleH =
    maxAllowedH / Math.max(1, unscaledH + (hasWeather ? weatherCaptionHeightUnscaledPx(baseScale) : 0));
  const floorScale = chart ? Math.min(MIN_HUD_SCALE, Math.floor(fitScaleW * 100) / 100) : MIN_HUD_SCALE;
  const effectiveScale = Math.max(floorScale, Math.floor(Math.min(baseScale, fitScaleW, fitScaleH) * 100) / 100);

  return {
    width: Math.min(maxAllowedW, roundToStep(unscaledW * effectiveScale, 4)),
    height: Math.min(
      maxAllowedH,
      roundToStep(
        unscaledH * effectiveScale +
          (hasWeather ? weatherCaptionHeightUnscaledPx(effectiveScale) * effectiveScale : 0),
        4,
      ),
    ),
    scale: effectiveScale,
    rows,
  };
}

export function estimateColorLegendSize(
  colorBy: ColorByMode,
  stops: readonly ColorLegendStop[] | undefined,
  viewportW = 1920,
): { width: number; height: number } | null {
  if (colorBy === "stage" || !stops || stops.length === 0) {
    return null;
  }
  const maxW = Math.max(180, viewportW - EDGE_MARGIN * 2);
  const titleW = colorBy.length * 7 + 10;
  const stopsW = stops.reduce((acc, s) => acc + 14 + s.label.length * 5.6 + 6, 0);
  const rawW = Math.ceil(22 + titleW + stopsW);
  const rows = rawW > maxW ? Math.ceil(rawW / maxW) : 1;
  return {
    width: Math.min(rawW, maxW),
    height: rows === 1 ? 26 : 12 + rows * 16,
  };
}

export const MIN_FITTED_OVERLAY_SCALE = 0.3;

export const MIN_CHAPTER_CARD_SCALE = 0.6;

export function scaleOverlaySize(
  size: { width: number; height: number },
  scale: number,
): { width: number; height: number } {
  return { width: Math.round(size.width * scale), height: Math.round(size.height * scale) };
}

export function estimateWatermarkSize(isPreview: boolean): { width: number; height: number } | null {
  return isPreview ? { width: 192, height: 28 } : null;
}

export function estimatePhotoCardSize(
  viewportW: number,
  viewportH: number,
  style: PhotoCardStyle = "corner",
  shrink = 1,
  scale = 1,
): { width: number; height: number } {
  const minDim = Math.min(viewportW, viewportH);
  const [minWidth, maxWidth, widthRatio, heightRatio] =
    style === "cinematic"
      ? [216, 340, 0.32, 0.64]
      : style === "polaroid"
        ? [184, 264, 0.25, 0.96]
        : [192, 280, 0.26, 0.82];
  const fullWidth = Math.min(maxWidth, Math.max(minWidth, minDim * widthRatio));
  const width = Math.round(Math.max(minWidth, fullWidth * shrink) * scale);
  const height = Math.round(width * heightRatio);
  return { width, height };
}

export function estimateChapterCardSize(viewportW: number): { width: number; height: number } {
  const width = Math.round(Math.min(340, Math.max(200, viewportW * 0.28)));
  return { width, height: 76 };
}

export function estimateFinalePosterSize(
  viewportW: number,
  viewportH: number,
): { width: number; height: number } {
  const maxW = Math.max(200, viewportW - EDGE_MARGIN * 2);
  const maxH = Math.max(140, viewportH - EDGE_MARGIN * 2);
  const width = Math.round(Math.min(maxW, 460));
  const height = Math.round(Math.min(maxH, 250));
  return { width, height };
}

export function estimateMapCreditRect(credits: readonly string[], frameW: number, frameH: number): Rect {
  const textW = formatMapAttributionCredits(credits).length * MAP_CREDIT_CHAR_WIDTH_PX;
  const boxW = Math.min(frameW, Math.ceil(textW + MAP_CREDIT_PADDING_X_PX));
  const lineW = Math.max(1, frameW - MAP_CREDIT_PADDING_X_PX - MAP_CREDIT_WRAP_SLACK_PX);
  const lines = Math.max(1, Math.ceil(textW / lineW));
  const boxH = lines * MAP_CREDIT_LINE_HEIGHT_PX + MAP_CREDIT_PADDING_Y_PX;
  const width = Math.min(frameW, boxW + MAP_CREDIT_SAFETY_PX);
  const height = Math.min(frameH, boxH + MAP_CREDIT_SAFETY_PX);
  return { x: frameW - width, y: frameH - height, width, height };
}

const CHIP_CHAR_WIDTH_PX = 6.2;
const CHIP_CHROME_PX = 18;
const STRIP_GAP_PX = 12;

export function creditStripRows(credits: readonly string[], chipLabel: string | null, dockWidth: number): number {
  const width = Math.max(1, dockWidth);
  const textW = formatMapAttributionCredits(credits).length * MAP_CREDIT_CHAR_WIDTH_PX;
  const chipW = chipLabel === null ? 0 : chipLabel.length * CHIP_CHAR_WIDTH_PX + CHIP_CHROME_PX;
  const lines = textW <= width ? 1 : Math.ceil(textW / Math.max(1, width - MAP_CREDIT_WRAP_SLACK_PX));
  if (chipLabel === null || chipW + STRIP_GAP_PX + textW <= width) {
    return lines;
  }
  return 1 + lines;
}
