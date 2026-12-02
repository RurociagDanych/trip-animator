import {
  type ColorByMode,
  type PanelPosition,
  type PhotoCardStyle,
  type RenderSpecV2,
  type StatisticMetric,
  type StatisticsPanelConfig,
  panelUsesWeatherMetric,
} from "../api/types";
import type {
  ClimbProgressMarker,
  ColorLegendStop,
  EvaluatedTimelineState,
  TimelineStage,
} from "./timeline";
import { CLIMB_CALLOUT_MIN_W, estimateClimbCalloutWidth } from "./climb-names";
import { formatElevation } from "./format";
import { formatMapAttributionCredits } from "./map-attribution";
import { MAX_WEATHER_LABEL_CHARS } from "./weather";

export interface ClimbCalloutTarget {
  id: string;
  screenX: number;
  screenY: number;
  /** Text drawn in the callout; its width sizes the slot. Missing means the minimum width. */
  summitName?: string | null;
  elevLabel?: string;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ViewportPadding {
  top: number;
  bottom: number;
  left: number;
  right: number;
}

export type HudSlotId =
  | "top-center"
  | "top-left"
  | "top-right"
  | "bottom-center"
  | "bottom-left"
  | "bottom-right"
  | "left-center"
  | "right-center";

export interface ScreenProjection {
  x: number;
  y: number;
  visible: boolean;
}

export interface ClimbCalloutSlot {
  id: string;
  rect: Rect;
  anchorX: number;
  anchorY: number;
}

export interface HudPlacement {
  rect: Rect;
  slot: HudSlotId;
  scale: number;
  /** Rows the panel is drawn in; always 1 for side panels. */
  rows: HudRowCount;
}

export type HudRowCount = 1 | 2;

export interface StageLayoutSolution {
  /** One entry per `spec.statistics_panels` item, in order; null when that panel is not drawn. */
  huds: (HudPlacement | null)[];
  colorLegend: {
    rect: Rect;
  } | null;
  photoCard: {
    rect: Rect;
    corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
    style: PhotoCardStyle;
  } | null;
  /**
   * Null when no card is active, when it has no free place at its chosen scale (photo cards can
   * hide it but never resize it), or while the finale poster covers it.
   */
  chapterCard: {
    rect: Rect;
    /**
     * Factor applied to the unscaled box: user scale x frame factor, reduced when the box had to be
     * fitted, never below `MIN_CHAPTER_CARD_SCALE`. Photo cards do not affect it.
     */
    scale: number;
  } | null;
  finalePoster: {
    rect: Rect;
  } | null;
  climbCallouts: ClimbCalloutSlot[];
  watermarkRect: Rect | null;
  mapCreditRect: Rect | null;
  fitPadding: ViewportPadding;
  followPadding: ViewportPadding;
}

const EDGE_MARGIN = 12;
const WATERMARK_MARGIN_RIGHT = 12;
const WATERMARK_MARGIN_BOTTOM = 28;
const WATERMARK_PANEL_GAP = 12;
const MAP_CREDIT_CHAR_WIDTH_PX = 5.8;
const MAP_CREDIT_PADDING_X_PX = 16;
const MAP_CREDIT_PADDING_Y_PX = 4;
const MAP_CREDIT_LINE_HEIGHT_PX = 16;
const MAP_CREDIT_WRAP_SLACK_PX = 60;
const MAP_CREDIT_SAFETY_PX = 4;
const MAP_CREDIT_GAP = 8;
const DEG2RAD = Math.PI / 180;
// MapLibre standard vertical FOV ~36.87 deg -> cameraToCenterDistance = 1.5 * H
const CAMERA_DISTANCE_FACTOR = 1.5;

export function rectsIntersect(a: Rect, b: Rect, gap = 0): boolean {
  return !(
    a.x + a.width + gap <= b.x ||
    b.x + b.width + gap <= a.x ||
    a.y + a.height + gap <= b.y ||
    b.y + b.height + gap <= a.y
  );
}

export function firstDrawnStatisticsPanelIndex(
  panels: readonly StatisticsPanelConfig[],
): number {
  return panels.findIndex((panel) => panel.enabled && panel.metrics.length > 0);
}

export function rectIntersectionArea(a: Rect, b: Rect): number {
  const xOverlap = Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x));
  const yOverlap = Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y));
  return xOverlap * yOverlap;
}

export function clampRectToViewport(
  rect: Rect,
  viewportW: number,
  viewportH: number,
  margin = EDGE_MARGIN,
): Rect {
  const maxX = Math.max(margin, viewportW - margin - rect.width);
  const maxY = Math.max(margin, viewportH - margin - rect.height);
  return {
    x: Math.round(Math.min(maxX, Math.max(margin, rect.x))),
    y: Math.round(Math.min(maxY, Math.max(margin, rect.y))),
    width: rect.width,
    height: rect.height,
  };
}

function roundToStep(value: number, step = 4): number {
  return Math.ceil(value / step) * step;
}

/**
 * Pure Web Mercator + clockwise bearing + perspective pitch projection
 * matching MapLibre 512px tile scale and asymmetric viewport padding.
 */
export function projectLngLatToScreen(
  lngLat: readonly [number, number],
  cameraCenter: readonly [number, number],
  zoom: number,
  pitchDeg: number,
  bearingDeg: number,
  viewportW: number,
  viewportH: number,
  padding: ViewportPadding = { top: 0, bottom: 0, left: 0, right: 0 },
): ScreenProjection {
  const [lon, latRaw] = lngLat;
  const [cLon, cLatRaw] = cameraCenter;
  if (
    !Number.isFinite(lon) ||
    !Number.isFinite(latRaw) ||
    !Number.isFinite(cLon) ||
    !Number.isFinite(cLatRaw) ||
    !Number.isFinite(zoom)
  ) {
    return { x: viewportW / 2, y: viewportH / 2, visible: false };
  }

  const clampLat = (v: number) => Math.min(85.05112878, Math.max(-85.05112878, v));
  const toWorld = (lo: number, la: number): [number, number] => {
    const sinLat = Math.sin(clampLat(la) * DEG2RAD);
    const wx = (lo + 180) / 360;
    const wy = 0.5 - Math.log((1 + sinLat) / (1 - sinLat)) / (4 * Math.PI);
    return [wx, wy];
  };

  const worldSize = 512 * Math.pow(2, zoom);
  const [wx, wy] = toWorld(lon, latRaw);
  const [cx, cy] = toWorld(cLon, cLatRaw);

  const dx = (wx - cx) * worldSize;
  const dy = (wy - cy) * worldSize;

  const bRad = -bearingDeg * DEG2RAD;
  const cosB = Math.cos(bRad);
  const sinB = Math.sin(bRad);
  const rx = dx * cosB - dy * sinB;
  const ry = dx * sinB + dy * cosB;

  const pitchRad = Math.min(60, Math.max(0, pitchDeg)) * DEG2RAD;
  const camDist = CAMERA_DISTANCE_FACTOR * Math.max(1, viewportH);
  const depth = camDist - ry * Math.sin(pitchRad);
  if (depth <= 10) {
    return { x: viewportW / 2, y: -viewportH, visible: false };
  }

  const scale = camDist / depth;
  const centerX = padding.left + (viewportW - padding.left - padding.right) / 2;
  const centerY = padding.top + (viewportH - padding.top - padding.bottom) / 2;
  const sx = centerX + rx * scale;
  const sy = centerY + ry * Math.cos(pitchRad) * scale;

  return {
    x: sx,
    y: sy,
    visible: sx >= -120 && sx <= viewportW + 120 && sy >= -120 && sy <= viewportH + 120,
  };
}

/** Unscaled height reserved below a panel for the provider caption, at panel scale 1. */
export const WEATHER_CAPTION_HEIGHT_PX = 18;
/** Minimum unscaled width of a panel with a weather metric, so the provider caption fits. */
export const WEATHER_CAPTION_MIN_WIDTH_PX = 168;
const WEATHER_CAPTION_FONT_PX = 10;

/** Caption scale divisor: below scale 1 the caption grows in panel units to stay readable. */
function captionScaleDivisor(scale: number): number {
  return Math.min(1, Math.max(0.01, scale));
}

/** Factor from on-screen px to unscaled panel px for the caption: 1 at scale 1 and above. */
export function weatherCaptionUnit(scale: number): number {
  return 1 / captionScaleDivisor(scale);
}

/** Caption font size in unscaled panel px; on screen it never drops below 10 px. */
export function weatherCaptionFontPx(scale: number): number {
  return WEATHER_CAPTION_FONT_PX / captionScaleDivisor(scale);
}

/** Caption box height in unscaled panel px, matching `weatherCaptionFontPx`. */
export function weatherCaptionHeightUnscaledPx(scale: number): number {
  return WEATHER_CAPTION_HEIGHT_PX / captionScaleDivisor(scale);
}

/** Minimum unscaled panel width for the caption, widened below scale 1 like the caption font. */
export function weatherCaptionMinWidthUnscaledPx(scale: number): number {
  return WEATHER_CAPTION_MIN_WIDTH_PX / captionScaleDivisor(scale);
}

const MONO_ADVANCE_EM = 0.6;
const WEATHER_GAP_PX = 6;
// Realistic extremes in either unit mode: "-40°C"/"140°F", "99.9 mm", "199.9 km/h" plus the
// two-letter compass point. A longer value overflows its reserved width.
const WEATHER_TEMPERATURE_CHARS = 5;
const WEATHER_PRECIPITATION_CHARS = 7;
const WEATHER_WIND_SPEED_CHARS = 10;
const WEATHER_COMPASS_CHARS = 2;

/**
 * Estimated unscaled value width of one weather metric: the longest value in either unit
 * mode in the monospace value font at `advanceEm` per character, plus its icon or arrow.
 * Null for other metrics.
 */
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

/** Portrait and square frames draw the panel this much larger than landscape frames. */
export const NARROW_FRAME_HUD_SCALE = 1.6;

// Longest realistic value of each other metric in monospace characters, in either unit mode:
// "Jan 28, 2026", "23:59:59", "Day 100", "999:59:59", "199.9 km/h", "29029 ft", "9999.9 km",
// "-23.5%", "199 bpm", "1999 W", "9839 ft/h". A longer value overflows its reserved width.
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

// Width of each metric label (see METRIC_LABELS in StatisticsHud) in em of the label font,
// measured in Chromium with Noto Sans, the worker's sans font. Labels set the cell width at
// small text sizes, where the label font stops at 9 px, and for "Temperature".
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

// Advance of the value font (Noto Mono with the panel's tight tracking), measured in Chromium.
const HUD_VALUE_ADVANCE_EM = 0.576;
// Widest activity short label ("Gravel/MTB") in em of the semibold chip font, measured in
// Chromium with Noto Sans.
const ACTIVITY_CHIP_LABEL_EM = 5.59;
// Chip padding (2 x 10 px), border (2 x 1 px) and the gap between icon and label (6 px).
const ACTIVITY_CHIP_FRAME_PX = 28;
// Reserve on top of the measured widths for a panel with a chart, which is drawn at exactly its
// rect and so cannot grow past it when another browser or font version draws wider text.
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

/**
 * Unscaled width reserved for one metric cell in a top or bottom panel: the wider of its label
 * and its longest realistic value, plus the safety reserve.
 */
export function estimateMetricCellWidth(metric: StatisticMetric, textSize: number): number {
  return Math.ceil(metricCellDrawnWidth(metric, textSize) * HUD_TEXT_SAFETY);
}

/** Unscaled width reserved for the activity chip with the widest activity label. */
export function estimateActivityChipWidth(textSize: number): number {
  return Math.ceil(activityChipDrawnWidth(textSize) * HUD_TEXT_SAFETY);
}

/** Panel size multiplier for a frame: 1.6 when the frame is not wider than tall, else 1. */
export function hudFrameScaleFactor(frameW: number, frameH: number): number {
  return frameH >= frameW ? NARROW_FRAME_HUD_SCALE : 1;
}

/** Padding in displayed px for a layout solved in frame px that is shown at `scale`. */
export function scaleViewportPadding(padding: ViewportPadding, scale: number): ViewportPadding {
  if (scale === 1) return padding;
  return {
    top: padding.top * scale,
    bottom: padding.bottom * scale,
    left: padding.left * scale,
    right: padding.right * scale,
  };
}

/** Splits metrics over two rows, the first row taking the extra one when the count is odd. */
export function splitMetricsIntoTwoRows<T>(metrics: readonly T[]): [T[], T[]] {
  const firstRowCount = Math.ceil(metrics.length / 2);
  return [metrics.slice(0, firstRowCount), metrics.slice(firstRowCount)];
}

/** Smallest scale the estimator draws a panel at. */
const MIN_HUD_SCALE = 0.35;

/** Elevation Chart box at chart size 1, drawn inside a top or bottom Statistics Panel. */
export const ELEVATION_CHART_WIDTH_PX = 236;
export const ELEVATION_CHART_HEIGHT_PX = 84;
const PANEL_BORDER_PX = 2;

/** Scale caps the solver tries, largest first, for a panel drawn at `scale` that collides: each 0.9 times the last. */
export function hudShrinkCaps(scale: number): number[] {
  const caps: number[] = [];
  for (let cap = Math.round(scale * 90) / 100; cap >= MIN_HUD_SCALE; cap = Math.round(cap * 90) / 100) {
    caps.push(cap);
  }
  return caps;
}

/** True when the panel draws its Elevation Chart: only top and bottom panels can hold it. */
export function panelDrawsElevationChart(config: StatisticsPanelConfig): boolean {
  return config.elevation_chart && (config.position === "top" || config.position === "bottom");
}

/** Chart box in panel px before the panel scale, rounded to whole pixels. */
export function elevationChartBoxSize(config: StatisticsPanelConfig): { width: number; height: number } {
  return scaleOverlaySize(
    { width: ELEVATION_CHART_WIDTH_PX, height: ELEVATION_CHART_HEIGHT_PX },
    config.elevation_chart_scale,
  );
}

/**
 * Deterministic analytical footprint estimator for StatisticsHud,
 * quantized to 4px increments so fitBounds boundsKey does not jitter on digit changes.
 * Clamps effectiveScale so tall vertical rails fit inside shorter canvases without clipping.
 * A panel with a weather metric also reserves room for the provider caption drawn below it.
 * A horizontal panel whose metrics do not fit in one row at the configured scale is split into
 * two rows (see `splitMetricsIntoTwoRows`) and shrinks only if two rows still do not fit.
 * `maxScale` caps the scale below the configured one, for the solver to shrink a panel that
 * collides with another.
 * An Elevation Chart sits beside the metrics at its own size; the panel is as tall as the taller
 * of the chart and the metrics, and the chart shrinks only with the whole panel. A panel with a
 * chart is drawn at exactly this width, so when two rows do not fit the frame even at the floor
 * scale it goes below that floor instead of letting the metrics run over the chart.
 */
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
    // The older flat reserve stays a floor. A panel without a chart grows past its rect when the
    // text is wider, so it takes the measured width without the safety reserve and only when the
    // text does not fit the rect after it is rounded up to the 4 px step.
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

const MIN_FITTED_OVERLAY_SCALE = 0.3;

/**
 * Smallest factor a chapter card is drawn at, also when the user scale asks for less.
 * Below it the card text is unreadable, so a card that does not fit at this factor is not drawn.
 */
export const MIN_CHAPTER_CARD_SCALE = 0.6;

/** Size of an unscaled overlay box drawn at `scale`, rounded to whole pixels. */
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
): { width: number; height: number } {
  const minDim = Math.min(viewportW, viewportH);
  const [minWidth, maxWidth, widthRatio, heightRatio] =
    style === "cinematic"
      ? [216, 340, 0.32, 0.64]
      : style === "polaroid"
        ? [184, 264, 0.25, 0.96]
        : [192, 280, 0.26, 0.82];
  const fullWidth = Math.min(maxWidth, Math.max(minWidth, minDim * widthRatio));
  const width = Math.round(Math.max(minWidth, fullWidth * shrink));
  const height = Math.round(width * heightRatio);
  return { width, height };
}

/** Unscaled chapter card box; the solver scales it with `scaleOverlaySize`. */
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

/**
 * Box reserved for the map credit in the bottom-right corner of the frame, in frame pixels.
 *
 * Sized from the text at 10 px with a per-character width above the render worker's font
 * (Noto Sans, at most 5.22 px measured) and above DejaVu Sans (5.58 px), the widest fallback
 * measured on a dev host, so the drawn credit always fits inside it. Text wider than the frame
 * wraps, which the estimate counts with slack for words that do not fill a line.
 */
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

// The chip's 10 px tabular text is a little wider per character than the credit; padding and
// border add 18 px, and the strip's gap-x-3 adds 12 px between the chip and the credit.
const CHIP_CHAR_WIDTH_PX = 6.2;
const CHIP_CHROME_PX = 18;
const STRIP_GAP_PX = 12;

/**
 * Rows the live credit strip needs at `dockWidth`: the chip and the credit share a row when both
 * fit, otherwise the chip takes its own row and the credit wraps over as many as it needs.
 */
export function creditStripRows(credits: readonly string[], chipLabel: string | null, dockWidth: number): number {
  const width = Math.max(1, dockWidth);
  const textW = formatMapAttributionCredits(credits).length * MAP_CREDIT_CHAR_WIDTH_PX;
  const chipW = chipLabel === null ? 0 : chipLabel.length * CHIP_CHAR_WIDTH_PX + CHIP_CHROME_PX;
  // Word wrapping leaves lines short of the full width, as in the in-frame credit estimate.
  const lines = textW <= width ? 1 : Math.ceil(textW / Math.max(1, width - MAP_CREDIT_WRAP_SLACK_PX));
  if (chipLabel === null || chipW + STRIP_GAP_PX + textW <= width) {
    return lines;
  }
  return 1 + lines;
}

function positionToNominalSlot(pos: PanelPosition): HudSlotId {
  switch (pos) {
    case "top":
      return "top-center";
    case "bottom":
      return "bottom-center";
    case "left":
      return "left-center";
    case "right":
      return "right-center";
  }
}

function slotToRect(
  slot: HudSlotId,
  width: number,
  height: number,
  viewportW: number,
  viewportH: number,
): Rect {
  let x = EDGE_MARGIN;
  let y = EDGE_MARGIN;

  switch (slot) {
    case "top-center":
      x = (viewportW - width) / 2;
      y = EDGE_MARGIN;
      break;
    case "top-left":
      x = EDGE_MARGIN;
      y = EDGE_MARGIN;
      break;
    case "top-right":
      x = viewportW - EDGE_MARGIN - width;
      y = EDGE_MARGIN;
      break;
    case "bottom-center":
      x = (viewportW - width) / 2;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "bottom-left":
      x = EDGE_MARGIN;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "bottom-right":
      x = viewportW - EDGE_MARGIN - width;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "left-center":
      x = EDGE_MARGIN;
      y = (viewportH - height) / 2;
      break;
    case "right-center":
      x = viewportW - EDGE_MARGIN - width;
      y = (viewportH - height) / 2;
      break;
  }

  return clampRectToViewport({ x, y, width, height }, viewportW, viewportH, EDGE_MARGIN);
}

function clampViewportPadding(
  pad: ViewportPadding,
  viewportW: number,
  viewportH: number,
  maxRatio = 0.55,
): ViewportPadding {
  let { top, bottom, left, right } = pad;
  const maxHoriz = Math.max(16, Math.floor(viewportW * maxRatio));
  const maxVert = Math.max(16, Math.floor(viewportH * maxRatio));

  if (left + right > maxHoriz) {
    const scale = maxHoriz / (left + right);
    left = Math.floor(left * scale);
    right = Math.floor(right * scale);
  }
  if (top + bottom > maxVert) {
    const scale = maxVert / (top + bottom);
    top = Math.floor(top * scale);
    bottom = Math.floor(bottom * scale);
  }
  return {
    top: Math.max(0, Math.round(top)),
    bottom: Math.max(0, Math.round(bottom)),
    left: Math.max(0, Math.round(left)),
    right: Math.max(0, Math.round(right)),
  };
}

/**
 * Clamps fitBounds padding strictly to <= 35% of actual canvas dimensions
 * so MapLibre never emits "Map cannot fit within canvas with the given bounds, padding, and/or offset."
 */
export function clampFitTrackPadding(
  pad: ViewportPadding,
  canvasW: number,
  canvasH: number,
): ViewportPadding {
  return clampViewportPadding(pad, Math.max(120, canvasW), Math.max(120, canvasH), 0.35);
}

function getSlotOrderForPreferred(preferred: HudSlotId): HudSlotId[] {
  switch (preferred) {
    case "top-center":
      return [
        "top-center",
        "top-right",
        "top-left",
        "right-center",
        "left-center",
        "bottom-center",
        "bottom-right",
        "bottom-left",
      ];
    case "bottom-center":
      return [
        "bottom-center",
        "bottom-right",
        "bottom-left",
        "right-center",
        "left-center",
        "top-center",
        "top-right",
        "top-left",
      ];
    case "left-center":
      return [
        "left-center",
        "top-left",
        "bottom-left",
        "right-center",
        "top-center",
        "bottom-center",
      ];
    case "right-center":
      return [
        "right-center",
        "top-right",
        "bottom-right",
        "left-center",
        "top-center",
        "bottom-center",
      ];
    default:
      return [preferred, "top-center", "bottom-center", "top-right", "bottom-right"];
  }
}

function slotToPanelPosition(slot: HudSlotId): PanelPosition {
  if (slot.startsWith("left")) return "left";
  if (slot.startsWith("right")) return "right";
  if (slot.startsWith("bottom")) return "bottom";
  return "top";
}

function pointToRectMinDistSq(px: number, py: number, r: Rect): number {
  const dx = px < r.x ? r.x - px : px > r.x + r.width ? px - (r.x + r.width) : 0;
  const dy = py < r.y ? r.y - py : py > r.y + r.height ? py - (r.y + r.height) : 0;
  return dx * dx + dy * dy;
}

function placeWatermark(
  defaultRect: Rect | null,
  hudRects: readonly Rect[],
): Rect | null {
  if (!defaultRect) return null;
  const covering = hudRects.filter((hud) => rectsIntersect(defaultRect, hud));
  if (covering.length === 0) return defaultRect;
  const isFree = (rect: Rect): boolean => !hudRects.some((hud) => rectsIntersect(rect, hud));
  const topmost = Math.min(...covering.map((hud) => hud.y));
  const candidates: Rect[] = [
    { ...defaultRect, y: topmost - WATERMARK_PANEL_GAP - defaultRect.height },
    { ...defaultRect, y: EDGE_MARGIN },
    { ...defaultRect, x: EDGE_MARGIN, y: EDGE_MARGIN },
  ];
  return candidates.find((rect) => rect.y >= EDGE_MARGIN && isFree(rect)) ?? defaultRect;
}

export interface SolveStageLayoutInput {
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  viewportW: number;
  viewportH: number;
  isPreview: boolean;
  hasActivePhoto: boolean;
  hasActiveChapterCard?: boolean;
  hasActiveFinalePoster?: boolean;
  climbCalloutTargets?: readonly ClimbCalloutTarget[];
  climbMarkers?: readonly ClimbProgressMarker[];
  followCamera?: {
    center: [number, number];
    zoom: number;
    pitch: number;
    bearing: number;
  };
  travelDurationS?: number;
  /** Credit lines the stage draws in the bottom-right corner; the solver keeps every overlay clear of them. */
  mapCredits?: readonly string[];
}

/**
 * Deterministic HUD, photo card, chapter card, and camera padding solver.
 * Produces identical rects and paddings for a given frame across editor, share, and /render/$jobId.
 */
export function solveStageLayout(input: SolveStageLayoutInput): StageLayoutSolution {
  const {
    stages,
    spec,
    evaluated,
    viewportW,
    viewportH,
    isPreview,
    hasActivePhoto,
    followCamera,
  } = input;

  const safeW = Math.max(240, Math.round(viewportW));
  const safeH = Math.max(240, Math.round(viewportH));
  const gutter = 20;

  const wmSize = estimateWatermarkSize(isPreview || spec.is_preview);
  const defaultWatermarkRect: Rect | null = wmSize
    ? clampRectToViewport(
        {
          x: safeW - WATERMARK_MARGIN_RIGHT - wmSize.width,
          y: safeH - WATERMARK_MARGIN_BOTTOM - wmSize.height,
          width: wmSize.width,
          height: wmSize.height,
        },
        safeW,
        safeH,
        0,
      )
    : null;
  const cornerReserve = defaultWatermarkRect;
  const mapCreditRect = input.mapCredits ? estimateMapCreditRect(input.mapCredits, safeW, safeH) : null;
  const liftClearOfCredit = (rect: Rect): Rect =>
    mapCreditRect && rectsIntersect(rect, mapCreditRect, MAP_CREDIT_GAP)
      ? { ...rect, y: mapCreditRect.y - MAP_CREDIT_GAP - rect.height }
      : rect;

  const chipPanelIndex = firstDrawnStatisticsPanelIndex(spec.statistics_panels);
  const hasActivityChip = evaluated.activeStage !== null;
  const panelPlans = spec.statistics_panels.map((panel, index) => {
    if (!panel.enabled || panel.metrics.length === 0) return null;
    const size = estimateStatisticsHudSize(
      panel,
      hasActivityChip && index === chipPanelIndex,
      safeW,
      safeH,
    );
    const slot = positionToNominalSlot(panel.position);
    return {
      panel,
      size,
      slot,
      rect: liftClearOfCredit(slotToRect(slot, size.width, size.height, safeW, safeH)),
    };
  });

  const basePad = 48;
  const frameFactor = hudFrameScaleFactor(safeW, safeH);
  const roundScale = (scale: number): number => Math.round(scale * 100) / 100;
  // The frame cap rounds down so a capped box never ends up a pixel wider than the frame.
  const largestOverlayScale = (base: { width: number; height: number }, requested: number): number =>
    Math.max(
      MIN_FITTED_OVERLAY_SCALE,
      Math.min(
        roundScale(requested),
        Math.floor(
          Math.min((safeW - EDGE_MARGIN * 2) / base.width, (safeH - EDGE_MARGIN * 2) / base.height) * 100,
        ) / 100,
      ),
    );

  const rawSafePad: ViewportPadding = {
    top: basePad,
    bottom: basePad,
    left: basePad,
    right: basePad,
  };

  for (const plan of panelPlans) {
    if (!plan) continue;
    const { slot, rect } = plan;
    if (slot.startsWith("top")) {
      rawSafePad.top = Math.max(rawSafePad.top, rect.y + rect.height + gutter);
    } else if (slot.startsWith("bottom")) {
      rawSafePad.bottom = Math.max(rawSafePad.bottom, safeH - rect.y + gutter);
    } else if (slot.startsWith("left")) {
      rawSafePad.left = Math.max(rawSafePad.left, rect.x + rect.width + gutter);
    } else if (slot.startsWith("right")) {
      rawSafePad.right = Math.max(rawSafePad.right, safeW - rect.x + gutter);
    }
  }
  const fitPadding = clampViewportPadding(rawSafePad, safeW, safeH);

  // Follow-marker padding adds subtle directional lookahead offset (<= 14% viewport)
  let followPadding: ViewportPadding = { ...fitPadding };
  if (spec.camera_mode === "follow-marker" && followCamera) {
    const lookaheadOffsetMax = Math.round(Math.min(safeW, safeH) * 0.14);
    const pCur = projectLngLatToScreen(
      evaluated.markerPosition,
      followCamera.center,
      followCamera.zoom,
      followCamera.pitch,
      followCamera.bearing,
      safeW,
      safeH,
      fitPadding,
    );
    const pPrev = projectLngLatToScreen(
      evaluated.previousPosition,
      followCamera.center,
      followCamera.zoom,
      followCamera.pitch,
      followCamera.bearing,
      safeW,
      safeH,
      fitPadding,
    );
    const dx = pCur.x - pPrev.x;
    const dy = pCur.y - pPrev.y;
    const len = Math.hypot(dx, dy);
    if (len > 1) {
      const ux = dx / len;
      const uy = dy / len;
      const shift = Math.min(lookaheadOffsetMax, Math.round(len * 0.4));
      followPadding = clampViewportPadding(
        {
          top: fitPadding.top + (uy < -0.25 ? Math.round(-uy * shift) : 0),
          bottom: fitPadding.bottom + (uy > 0.25 ? Math.round(uy * shift) : 0),
          left: fitPadding.left + (ux < -0.25 ? Math.round(-ux * shift) : 0),
          right: fitPadding.right + (ux > 0.25 ? Math.round(ux * shift) : 0),
        },
        safeW,
        safeH,
      );
    }
  }

  // In follow-marker mode the camera is centered on the active marker with followPadding
  // reserving clearance for the nominal HUD edge, so a panel stays anchored at its nominal slot
  // unless the active marker itself collides with it (e.g. under a custom camera offset or
  // extreme viewport aspect ratio) or it overlaps an earlier panel. The 300 penalty keeps an
  // earlier panel off the nominal rect of a later one, which would force that one to move too.
  const markerScreen =
    spec.camera_mode === "follow-marker" &&
    followCamera &&
    stages.some((s) => s.points.length > 0)
      ? projectLngLatToScreen(
          evaluated.markerPosition,
          followCamera.center,
          followCamera.zoom,
          followCamera.pitch,
          followCamera.bearing,
          safeW,
          safeH,
          followPadding,
        )
      : null;
  const markerMargin = 16;
  const markerHitsRect = (rect: Rect): boolean =>
    markerScreen !== null &&
    markerScreen.visible &&
    markerScreen.x >= rect.x - markerMargin &&
    markerScreen.x <= rect.x + rect.width + markerMargin &&
    markerScreen.y >= rect.y - markerMargin &&
    markerScreen.y <= rect.y + rect.height + markerMargin;

  const huds: StageLayoutSolution["huds"] = [];
  const placedHudRects: Rect[] = [];
  for (let planIndex = 0; planIndex < panelPlans.length; planIndex++) {
    const plan = panelPlans[planIndex];
    if (!plan) {
      huds.push(null);
      continue;
    }
    const { panel, size, slot: nominalSlot, rect: nominalRect } = plan;
    const laterNominalRects = panelPlans
      .slice(planIndex + 1)
      .filter((later): later is NonNullable<typeof later> => later !== null)
      .map((later) => later.rect);
    const hitsPlaced = (rect: Rect): boolean =>
      placedHudRects.some((placed) => rectsIntersect(rect, placed, 8));
    const markerBlocks = (rect: Rect): boolean => panel.collision_avoidance && markerHitsRect(rect);

    let resolved: HudPlacement = { rect: nominalRect, slot: nominalSlot, scale: size.scale, rows: size.rows };
    if (markerBlocks(nominalRect) || hitsPlaced(nominalRect)) {
      // A panel with the chart stays on the top or bottom edge: the chart is not drawn beside the rail.
      const candidateSlots = getSlotOrderForPreferred(nominalSlot).filter(
        (slot) => !panelDrawsElevationChart(panel) || ["top", "bottom"].includes(slotToPanelPosition(slot)),
      );
      const scanSlots = (maxScale: number) => {
        const slotDimensions = (slot: HudSlotId) => {
          const panelPos = slotToPanelPosition(slot);
          if (panelPos === panel.position && maxScale === Infinity) {
            return size;
          }
          return estimateStatisticsHudSize(
            { ...panel, position: panelPos },
            hasActivityChip && planIndex === chipPanelIndex,
            safeW,
            safeH,
            maxScale,
          );
        };

        let bestSlot: HudSlotId = nominalSlot;
        let bestDim = size;
        let bestRect = nominalRect;
        let bestScore = Infinity;

        for (let sIdx = 0; sIdx < candidateSlots.length; sIdx++) {
          const slot = candidateSlots[sIdx]!;
          const dim = slotDimensions(slot);
          const rect = liftClearOfCredit(slotToRect(slot, dim.width, dim.height, safeW, safeH));

          let score = markerBlocks(rect) ? 10_000 : 0;
          if (hitsPlaced(rect)) {
            score += 10_000;
          }
          if (laterNominalRects.some((later) => rectsIntersect(rect, later, 8))) {
            score += 300;
          }
          if (cornerReserve && rectsIntersect(rect, cornerReserve, 8)) {
            score += 800;
          }
          if (mapCreditRect && rectsIntersect(rect, mapCreditRect)) {
            score += 10_000;
          }
          if (slot !== nominalSlot) {
            const sameEdge = slot.split("-")[0] === nominalSlot.split("-")[0];
            score += sameEdge ? 120 + sIdx * 10 : 240 + sIdx * 10;
          }

          if (score < bestScore) {
            bestScore = score;
            bestSlot = slot;
            bestDim = dim;
            bestRect = rect;
          }
        }
        return { slot: bestSlot, dim: bestDim, rect: bestRect, score: bestScore };
      };

      let best = scanSlots(Infinity);
      // The chart panel cannot move to a rail, so when every top and bottom slot is taken it
      // shrinks, chart included, until a slot is free.
      if (panelDrawsElevationChart(panel)) {
        for (const cap of hudShrinkCaps(best.dim.scale)) {
          if (best.score < 10_000) break;
          best = scanSlots(cap);
        }
      }

      resolved = {
        rect: clampRectToViewport(best.rect, safeW, safeH, EDGE_MARGIN),
        slot: best.slot,
        scale: best.dim.scale,
        rows: best.dim.rows,
      };
    }
    huds.push(resolved);
    placedHudRects.push(resolved.rect);
  }

  const watermarkRect = placeWatermark(
    defaultWatermarkRect,
    mapCreditRect ? [...placedHudRects, mapCreditRect] : placedHudRects,
  );
  const overlayCorner = watermarkRect;
  const cornerObstacles: Rect[] = [];
  if (overlayCorner) cornerObstacles.push(overlayCorner);
  if (mapCreditRect) cornerObstacles.push(mapCreditRect);
  const bottomRightTop = (gap: number): number =>
    Math.min(
      overlayCorner ? overlayCorner.y - gap : safeH - EDGE_MARGIN,
      mapCreditRect ? mapCreditRect.y - gap : Infinity,
    );

  /** Boxes of `size` 12 px above, below, left and right of each obstacle, aligned to the frame or the obstacle. */
  const rectsBeside = (obstacles: readonly Rect[], size: { width: number; height: number }): Rect[] => {
    const box = (x: number, y: number): Rect => ({ x, y, width: size.width, height: size.height });
    const columns = [EDGE_MARGIN, Math.round((safeW - size.width) / 2), safeW - EDGE_MARGIN - size.width];
    const centerY = Math.round((safeH - size.height) / 2);
    return obstacles.flatMap((obstacle) => [
      ...[obstacle.y + obstacle.height + 12, obstacle.y - 12 - size.height].flatMap((y) =>
        columns.map((x) => box(x, y)),
      ),
      ...[obstacle.x + obstacle.width + 12, obstacle.x - 12 - size.width].flatMap((x) =>
        [obstacle.y, obstacle.y + obstacle.height - size.height, centerY].map((y) => box(x, y)),
      ),
    ]);
  };

  const legendSize = estimateColorLegendSize(spec.color_by, evaluated.colorLegendStops, safeW);
  let resolvedColorLegend: StageLayoutSolution["colorLegend"] = null;
  if (legendSize) {
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    obstacles.push(...cornerObstacles);

    const lgW = legendSize.width;
    const lgH = legendSize.height;
    const legendCandidates: Rect[] = [
      { x: safeW - EDGE_MARGIN - lgW, y: EDGE_MARGIN, width: lgW, height: lgH },
      { x: EDGE_MARGIN, y: EDGE_MARGIN, width: lgW, height: lgH },
      { x: Math.round((safeW - lgW) / 2), y: EDGE_MARGIN, width: lgW, height: lgH },
      ...placedHudRects.flatMap((hudRect) => [
        {
          x: safeW - EDGE_MARGIN - lgW,
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
        {
          x: Math.round((safeW - lgW) / 2),
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
        {
          x: EDGE_MARGIN,
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
      ]),
      {
        x: safeW - EDGE_MARGIN - lgW,
        y: bottomRightTop(10) - lgH,
        width: lgW,
        height: lgH,
      },
      {
        x: EDGE_MARGIN,
        y: safeH - EDGE_MARGIN - lgH,
        width: lgW,
        height: lgH,
      },
      {
        x: Math.round((safeW - lgW) / 2),
        y: safeH - EDGE_MARGIN - lgH,
        width: lgW,
        height: lgH,
      },
      ...placedHudRects.flatMap((hudRect) => [
        {
          x: safeW - EDGE_MARGIN - lgW,
          y: hudRect.y - 10 - lgH,
          width: lgW,
          height: lgH,
        },
        {
          x: Math.round((safeW - lgW) / 2),
          y: hudRect.y - 10 - lgH,
          width: lgW,
          height: lgH,
        },
      ]),
    ];

    let bestLegendRect = clampRectToViewport(legendCandidates[0]!, safeW, safeH, EDGE_MARGIN);
    let bestLegendScore = Infinity;
    for (let i = 0; i < legendCandidates.length; i++) {
      const clamped = clampRectToViewport(legendCandidates[i]!, safeW, safeH, EDGE_MARGIN);
      let score = i * 4;
      for (const obs of obstacles) {
        if (rectsIntersect(clamped, obs, 8)) {
          score += 2000 + rectIntersectionArea(clamped, obs);
        }
      }
      if (score < bestLegendScore) {
        bestLegendScore = score;
        bestLegendRect = clamped;
      }
    }
    if (mapCreditRect && bestLegendScore >= 2000) {
      const free = rectsBeside(obstacles, { width: lgW, height: lgH })
        .map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN))
        .filter((rect) => !obstacles.some((obstacle) => rectsIntersect(rect, obstacle, 8)));
      if (free.length > 0) bestLegendRect = free[0]!;
    }
    resolvedColorLegend = { rect: bestLegendRect };
  }

  const photoStyle: PhotoCardStyle = spec.photo_card_style ?? "corner";
  let resolvedPhotoCard: StageLayoutSolution["photoCard"] = null;
  if (hasActivePhoto) {
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    obstacles.push(...cornerObstacles);

    let markerScreen: { x: number; y: number } | null = null;
    if (followCamera) {
      const scr = projectLngLatToScreen(
        evaluated.markerPosition,
        followCamera.center,
        followCamera.zoom,
        followCamera.pitch,
        followCamera.bearing,
        safeW,
        safeH,
        followPadding,
      );
      if (scr.visible) {
        markerScreen = { x: scr.x, y: scr.y };
      }
    }

    type PhotoCandidate = {
      corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
      rect: Rect;
    };
    const cornerCandidates = (card: { width: number; height: number }): PhotoCandidate[] => [
      {
        corner: "top-right",
        rect: {
          x: safeW - EDGE_MARGIN - card.width,
          y: EDGE_MARGIN,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "bottom-right",
        rect: {
          x: safeW - EDGE_MARGIN - card.width,
          y: bottomRightTop(12) - card.height,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "top-left",
        rect: {
          x: EDGE_MARGIN,
          y: EDGE_MARGIN,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "bottom-left",
        rect: {
          x: EDGE_MARGIN,
          y: safeH - EDGE_MARGIN - card.height,
          width: card.width,
          height: card.height,
        },
      },
    ];
    const cornerLabel = (rect: Rect): PhotoCandidate["corner"] => {
      const vertical = rect.y + rect.height / 2 < safeH / 2 ? "top" : "bottom";
      const horizontal = rect.x + rect.width / 2 < safeW / 2 ? "left" : "right";
      return `${vertical}-${horizontal}`;
    };
    const hudRelativeCandidates = (card: { width: number; height: number }): PhotoCandidate[] => {
      const rects: Rect[] = [];
      const rightX = safeW - EDGE_MARGIN - card.width;
      for (const hudRect of placedHudRects) {
        const belowY = hudRect.y + hudRect.height + 12;
        const aboveY = hudRect.y - 12 - card.height;
        for (const y of [belowY, aboveY]) {
          rects.push({ x: rightX, y, width: card.width, height: card.height });
          rects.push({ x: EDGE_MARGIN, y, width: card.width, height: card.height });
        }
      }
      const middleY = Math.round((safeH - card.height) / 2);
      rects.push({ x: rightX, y: middleY, width: card.width, height: card.height });
      rects.push({ x: EDGE_MARGIN, y: middleY, width: card.width, height: card.height });
      return rects.map((rect) => {
        const clamped = clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN);
        return { corner: cornerLabel(clamped), rect: clamped };
      });
    };
    const hitsHud = (rect: Rect): boolean =>
      placedHudRects.some((hudRect) => rectsIntersect(rect, hudRect, 10));
    const scoreCandidates = (
      candidates: PhotoCandidate[],
      against: readonly Rect[] = obstacles,
    ): { candidate: PhotoCandidate; score: number } => {
      let best = { candidate: candidates[0]!, score: Infinity };
      for (let i = 0; i < candidates.length; i++) {
        const cand = candidates[i]!;
        const clamped = clampRectToViewport(cand.rect, safeW, safeH, EDGE_MARGIN);
        let score = i * 5;
        for (const obs of against) {
          if (rectsIntersect(clamped, obs, 10)) {
            score += 2000 + rectIntersectionArea(clamped, obs);
          }
        }
        if (markerScreen) {
          const dSq = pointToRectMinDistSq(markerScreen.x, markerScreen.y, clamped);
          if (dSq < 2500) {
            score += 500 - Math.sqrt(dSq) * 5;
          }
        }
        if (score < best.score) {
          best = { candidate: { corner: cand.corner, rect: clamped }, score };
        }
      }
      return best;
    };

    const placePhoto = (against: readonly Rect[]): { candidate: PhotoCandidate; score: number } => {
      let best = scoreCandidates(cornerCandidates(estimatePhotoCardSize(safeW, safeH, photoStyle)), against);
      if (placedHudRects.length > 1 && hitsHud(best.candidate.rect)) {
        for (const shrink of [1, 0.85, 0.7]) {
          const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink);
          const attempt = scoreCandidates([...cornerCandidates(card), ...hudRelativeCandidates(card)], against);
          if (attempt.score < best.score) best = attempt;
          if (!hitsHud(best.candidate.rect)) break;
        }
      }
      return best;
    };

    let best = placePhoto(obstacles);
    const hitsFixed = (rect: Rect): boolean => obstacles.some((obstacle) => rectsIntersect(rect, obstacle));
    if (hitsFixed(best.candidate.rect)) {
      for (const shrink of [1, 0.85, 0.7]) {
        const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink);
        const free = rectsBeside(obstacles, card)
          .map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN))
          .filter((rect) => !hitsFixed(rect))
          .map((rect) => ({ corner: cornerLabel(rect), rect }));
        if (free.length > 0) {
          best = scoreCandidates(free);
          break;
        }
      }
    }

    resolvedPhotoCard = { ...best.candidate, style: photoStyle };
  }

  const activeChapter = input.hasActiveChapterCard ?? Boolean(evaluated.chapterCard);
  let resolvedChapterCard: StageLayoutSolution["chapterCard"] = null;
  if (activeChapter) {
    const chBase = estimateChapterCardSize(safeW);
    const surroundings = (photo: StageLayoutSolution["photoCard"]): Rect[] => {
      const obstacles: Rect[] = [];
      obstacles.push(...placedHudRects);
      if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
      if (photo) obstacles.push(photo.rect);
      obstacles.push(...cornerObstacles);
      return obstacles;
    };
    // The size is chosen without the photo card, so a photo that appears while the card is
    // shown can only move the card, never resize it.
    const sizingSurroundings = surroundings(null);
    const drawingSurroundings = surroundings(resolvedPhotoCard);

    const scoreChapterCandidates = (
      candidates: Rect[],
      obstacles: readonly Rect[],
    ): { rect: Rect; score: number } => {
      let best = { rect: clampRectToViewport(candidates[0]!, safeW, safeH, EDGE_MARGIN), score: Infinity };
      for (let i = 0; i < candidates.length; i++) {
        const clamped = clampRectToViewport(candidates[i]!, safeW, safeH, EDGE_MARGIN);
        let score = i * 4;
        for (const obs of obstacles) {
          if (rectsIntersect(clamped, obs, 8)) {
            score += 2000 + rectIntersectionArea(clamped, obs);
          }
        }
        if (score < best.score) {
          best = { rect: clamped, score };
        }
      }
      return best;
    };
    const placeChapterCard = (
      chSize: { width: number; height: number },
      obstacles: readonly Rect[],
    ): Rect | null => {
      const chapterCollides = (rect: Rect): boolean =>
        obstacles.some((obstacle) => rectsIntersect(rect, obstacle));
      const chapterCandidates: Rect[] = [
        {
          x: EDGE_MARGIN,
          y: safeH - EDGE_MARGIN - chSize.height,
          width: chSize.width,
          height: chSize.height,
        },
        {
          x: Math.round((safeW - chSize.width) / 2),
          y: safeH - EDGE_MARGIN - chSize.height,
          width: chSize.width,
          height: chSize.height,
        },
        {
          x: EDGE_MARGIN,
          y: safeH - EDGE_MARGIN - chSize.height,
          width: chSize.width,
          height: chSize.height,
        },
        {
          x: safeW - EDGE_MARGIN - chSize.width,
          y: bottomRightTop(12) - chSize.height,
          width: chSize.width,
          height: chSize.height,
        },
        {
          x: EDGE_MARGIN,
          y: EDGE_MARGIN,
          width: chSize.width,
          height: chSize.height,
        },
        {
          x: safeW - EDGE_MARGIN - chSize.width,
          y: EDGE_MARGIN,
          width: chSize.width,
          height: chSize.height,
        },
      ];
      const hudRelative: Rect[] = [];
      const centerX = Math.round((safeW - chSize.width) / 2);
      for (const hudRect of placedHudRects) {
        for (const y of [hudRect.y + hudRect.height + 12, hudRect.y - 12 - chSize.height]) {
          for (const x of [EDGE_MARGIN, centerX, safeW - EDGE_MARGIN - chSize.width]) {
            hudRelative.push({ x, y, width: chSize.width, height: chSize.height });
          }
        }
      }
      let bestChapter = scoreChapterCandidates(chapterCandidates, obstacles);
      if (placedHudRects.length > 1 && placedHudRects.some((hudRect) => rectsIntersect(bestChapter.rect, hudRect, 8))) {
        const attempt = scoreChapterCandidates([...chapterCandidates, ...hudRelative], obstacles);
        if (attempt.score < bestChapter.score) bestChapter = attempt;
      }
      if (chapterCollides(bestChapter.rect)) {
        const free = [...chapterCandidates, ...hudRelative, ...rectsBeside(obstacles, chSize)]
          .map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN))
          .filter((rect) => !chapterCollides(rect));
        if (free.length === 0) return null;
        bestChapter = scoreChapterCandidates(free, obstacles);
      }
      return bestChapter.rect;
    };

    let chapterScale = Math.max(
      MIN_CHAPTER_CARD_SCALE,
      largestOverlayScale(chBase, spec.chapter_card_scale * frameFactor),
    );
    let sizingRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale), sizingSurroundings);
    while (!sizingRect && chapterScale > MIN_CHAPTER_CARD_SCALE) {
      chapterScale = Math.max(MIN_CHAPTER_CARD_SCALE, roundScale(chapterScale * 0.9));
      sizingRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale), sizingSurroundings);
    }
    const chapterRect = sizingRect
      ? placeChapterCard(scaleOverlaySize(chBase, chapterScale), drawingSurroundings)
      : null;
    resolvedChapterCard = chapterRect ? { rect: chapterRect, scale: chapterScale } : null;
  }

  const activeFinale =
    input.hasActiveFinalePoster ?? (spec.show_finale_poster && evaluated.progressRatio >= 0.999);
  let resolvedFinalePoster: StageLayoutSolution["finalePoster"] = null;
  if (activeFinale) {
    const fpSize = estimateFinalePosterSize(safeW, safeH);
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    if (resolvedPhotoCard) obstacles.push(resolvedPhotoCard.rect);
    if (resolvedChapterCard) obstacles.push(resolvedChapterCard.rect);
    obstacles.push(...cornerObstacles);

    const cx = Math.round((safeW - fpSize.width) / 2);
    const cy = Math.round((safeH - fpSize.height) / 2);
    const posterCandidates: Rect[] = [
      { x: cx, y: cy, width: fpSize.width, height: fpSize.height },
      {
        x: cx,
        y: Math.max(EDGE_MARGIN, cy - 60),
        width: fpSize.width,
        height: fpSize.height,
      },
      {
        x: cx,
        y: Math.min(safeH - EDGE_MARGIN - fpSize.height, cy + 60),
        width: fpSize.width,
        height: fpSize.height,
      },
      ...(placedHudRects.length > 0 ? placedHudRects : [null]).map((hudRect) => ({
        x: Math.max(EDGE_MARGIN, hudRect ? hudRect.x + hudRect.width + 12 : cx),
        y: cy,
        width: fpSize.width,
        height: fpSize.height,
      })),
    ];

    const bestPoster = (candidates: readonly Rect[], against: readonly Rect[]): Rect => {
      let bestPosterRect = clampRectToViewport(candidates[0]!, safeW, safeH, EDGE_MARGIN);
      let bestPosterScore = Infinity;
      for (let i = 0; i < candidates.length; i++) {
        const clamped = clampRectToViewport(candidates[i]!, safeW, safeH, EDGE_MARGIN);
        let score = i * 5;
        for (const obs of against) {
          if (rectsIntersect(clamped, obs, 8)) {
            score += 2000 + rectIntersectionArea(clamped, obs);
          }
        }
        if (score < bestPosterScore) {
          bestPosterScore = score;
          bestPosterRect = clamped;
        }
      }
      return bestPosterRect;
    };
    const hitsAny = (rect: Rect, against: readonly Rect[]): boolean =>
      against.some((obstacle) => rectsIntersect(rect, obstacle));

    let posterRect = bestPoster(posterCandidates, obstacles);
    if (hitsAny(posterRect, obstacles)) {
      const wider = [
        ...posterCandidates,
        { x: cx, y: EDGE_MARGIN, width: fpSize.width, height: fpSize.height },
        { x: cx, y: safeH - EDGE_MARGIN - fpSize.height, width: fpSize.width, height: fpSize.height },
        ...rectsBeside(obstacles, fpSize),
      ].map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN));
      const free = wider.filter((rect) => !hitsAny(rect, obstacles));
      if (free.length > 0) {
        posterRect = bestPoster(free, obstacles);
      } else {
        // The poster keeps its size and the chapter card under it gives way: it is not drawn
        // while the poster covers it.
        const fixedObstacles = obstacles.filter((obstacle) => obstacle !== resolvedChapterCard?.rect);
        const clearOfFixed = wider.filter((rect) => !hitsAny(rect, fixedObstacles));
        const clearOfWatermark = wider.filter((rect) => !cornerObstacles.some((corner) => rectsIntersect(rect, corner)));
        posterRect = bestPoster(
          clearOfFixed.length > 0 ? clearOfFixed : clearOfWatermark.length > 0 ? clearOfWatermark : wider,
          fixedObstacles,
        );
        if (resolvedChapterCard && rectsIntersect(posterRect, resolvedChapterCard.rect)) resolvedChapterCard = null;
      }
    }
    resolvedFinalePoster = { rect: posterRect };
  }

  const resolvedClimbCallouts: ClimbCalloutSlot[] = [];
  const calloutTargets: ClimbCalloutTarget[] = [];
  const isCalloutAnchorOnScreen = (screenX: number, screenY: number) =>
    Number.isFinite(screenX) &&
    Number.isFinite(screenY) &&
    screenX >= -24 &&
    screenX <= safeW + 24 &&
    screenY >= -24 &&
    screenY <= safeH + 24;

  if (spec.show_climb_callouts !== false) {
    if (input.climbCalloutTargets && input.climbCalloutTargets.length > 0) {
      for (const target of input.climbCalloutTargets) {
        if (isCalloutAnchorOnScreen(target.screenX, target.screenY)) {
          calloutTargets.push(target);
        }
      }
    } else if (input.climbMarkers && followCamera) {
      for (const c of input.climbMarkers) {
        if (!c.reached || !c.summitName) continue;
        const scr = projectLngLatToScreen(
          c.summitPosition,
          followCamera.center,
          followCamera.zoom,
          followCamera.pitch,
          followCamera.bearing,
          safeW,
          safeH,
          followPadding,
        );
        if (scr.visible && isCalloutAnchorOnScreen(scr.x, scr.y)) {
          calloutTargets.push({
            id: c.id,
            screenX: scr.x,
            screenY: scr.y,
            summitName: c.summitName,
            elevLabel: formatElevation(c.summitElevM, spec.units),
          });
        }
      }
    }
  }

  if (calloutTargets.length > 0) {
    const pillH = 32;
    const staticObstacles: Rect[] = [];
    staticObstacles.push(...placedHudRects);
    if (resolvedColorLegend) staticObstacles.push(resolvedColorLegend.rect);
    if (resolvedPhotoCard) staticObstacles.push(resolvedPhotoCard.rect);
    if (resolvedChapterCard) staticObstacles.push(resolvedChapterCard.rect);
    if (resolvedFinalePoster) staticObstacles.push(resolvedFinalePoster.rect);
    staticObstacles.push(...cornerObstacles);

    for (const target of calloutTargets) {
      const pillW = target.summitName
        ? estimateClimbCalloutWidth(target.summitName, target.elevLabel ?? "")
        : CLIMB_CALLOUT_MIN_W;
      const offsets: [number, number][] = [
        [-pillW / 2, -pillH - 12],
        [14, -pillH / 2],
        [-pillW - 14, -pillH / 2],
        [-pillW / 2, 14],
      ];
      let chosenRect: Rect | null = null;
      let bestScore = Infinity;

      for (let i = 0; i < offsets.length; i++) {
        const [ox, oy] = offsets[i]!;
        const cand = clampRectToViewport(
          {
            x: target.screenX + ox,
            y: target.screenY + oy,
            width: pillW,
            height: pillH,
          },
          safeW,
          safeH,
          EDGE_MARGIN,
        );
        let score = i * 4;
        for (const obs of staticObstacles) {
          if (rectsIntersect(cand, obs, 6)) {
            score += 2000 + rectIntersectionArea(cand, obs);
          }
        }
        for (const placed of resolvedClimbCallouts) {
          if (rectsIntersect(cand, placed.rect, 6)) {
            score += 1500 + rectIntersectionArea(cand, placed.rect);
          }
        }
        if (score < bestScore) {
          bestScore = score;
          chosenRect = cand;
        }
      }

      if (chosenRect && bestScore < 1500) {
        resolvedClimbCallouts.push({
          id: target.id,
          rect: chosenRect,
          anchorX: target.screenX,
          anchorY: target.screenY,
        });
      }
    }
  }

  return {
    huds,
    colorLegend: resolvedColorLegend,
    photoCard: resolvedPhotoCard,
    chapterCard: resolvedChapterCard,
    finalePoster: resolvedFinalePoster,
    climbCallouts: resolvedClimbCallouts,
    watermarkRect,
    mapCreditRect,
    fitPadding,
    followPadding,
  };
}
