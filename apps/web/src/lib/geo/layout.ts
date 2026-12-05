import {
  type ClimbCategory,
  type ColorByMode,
  type PanelPosition,
  type PhotoCardPosition,
  type PhotoCardStyle,
  type RenderSpecV2,
  type StatisticMetric,
  type StatisticsPanelConfig,
  panelUsesWeatherMetric,
  resolveClimbCalloutScale,
  resolvePhotoCardPosition,
  resolvePhotoCardScale,
} from "../api/types";
import type {
  ClimbProgressMarker,
  ColorLegendStop,
  EvaluatedTimelineState,
  TimelineStage,
} from "./timeline";
import { CATEGORY_RANK, CLIMB_CALLOUT_MIN_W, estimateClimbCalloutWidth } from "./climb-names";
import { formatElevation } from "./format";
import { formatMapAttributionCredits } from "./map-attribution";
import { MAX_WEATHER_LABEL_CHARS } from "./weather";

export interface ClimbCalloutTarget {
  id: string;
  screenX: number;
  screenY: number;
  summitName?: string | null;
  elevLabel?: string;
  category?: ClimbCategory;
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
  scale: number;
}

export interface HudPlacement {
  rect: Rect;
  slot: HudSlotId;
  scale: number;
  rows: HudRowCount;
}

export type HudRowCount = 1 | 2;

export interface StageLayoutSolution {
  huds: (HudPlacement | null)[];
  colorLegend: {
    rect: Rect;
  } | null;
  photoCard: {
    rect: Rect;
    corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
    style: PhotoCardStyle;
    scale: number;
  } | null;
  chapterCard: {
    rect: Rect;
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
const PHOTO_CARD_EDGE_GAP = 12;
const PHOTO_MARKER_CLEARANCE_PX = 40;
const PHOTO_CARD_MIN_FITTED_SCALE = 0.5;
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

export function leaderEndpointForRect(
  rect: Rect,
  anchorX: number,
  anchorY: number,
): [number, number] {
  const edgeX = Math.min(rect.x + rect.width, Math.max(rect.x, anchorX));
  const edgeY = Math.min(rect.y + rect.height, Math.max(rect.y, anchorY));
  return [edgeX, edgeY];
}

function segmentsProperlyIntersect(
  ax: number,
  ay: number,
  bx: number,
  by: number,
  cx: number,
  cy: number,
  dx: number,
  dy: number,
): boolean {
  const orient = (px: number, py: number, qx: number, qy: number, rx: number, ry: number) =>
    (qx - px) * (ry - py) - (qy - py) * (rx - px);
  const o1 = orient(ax, ay, bx, by, cx, cy);
  const o2 = orient(ax, ay, bx, by, dx, dy);
  const o3 = orient(cx, cy, dx, dy, ax, ay);
  const o4 = orient(cx, cy, dx, dy, bx, by);
  return ((o1 > 0 && o2 < 0) || (o1 < 0 && o2 > 0)) && ((o3 > 0 && o4 < 0) || (o3 < 0 && o4 > 0));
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

export function projectLngLatToScreen(
  lngLat: readonly [number, number],
  cameraCenter: readonly [number, number],
  zoom: number,
  pitchDeg: number,
  bearingDeg: number,
  viewportW: number,
  viewportH: number,
  padding: ViewportPadding = { top: 0, bottom: 0, left: 0, right: 0 },
  opticalScale = 1,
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
  const rawX = centerX + rx * scale;
  const rawY = centerY + ry * Math.cos(pitchRad) * scale;
  const effScale = Number.isFinite(opticalScale) && opticalScale > 0 ? opticalScale : 1;
  const sx = effScale === 1 ? rawX : viewportW / 2 + (rawX - viewportW / 2) * effScale;
  const sy = effScale === 1 ? rawY : viewportH / 2 + (rawY - viewportH / 2) * effScale;

  return {
    x: sx,
    y: sy,
    visible: sx >= -120 && sx <= viewportW + 120 && sy >= -120 && sy <= viewportH + 120,
  };
}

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

const MIN_FITTED_OVERLAY_SCALE = 0.3;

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
    opticalScale?: number;
  };
  markerScreen?: { x: number; y: number } | null;
  travelDurationS?: number;
  mapCredits?: readonly string[];
}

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
      followCamera.opticalScale,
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
      followCamera.opticalScale,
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
          followCamera.opticalScale,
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

  const activeChapter = input.hasActiveChapterCard ?? Boolean(evaluated.chapterCard);
  let chapterSlot: StageLayoutSolution["chapterCard"] = null;
  let resolvedChapterCard: StageLayoutSolution["chapterCard"] = null;
  if (spec.show_chapter_cards || activeChapter) {
    const chBase = estimateChapterCardSize(safeW);
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    obstacles.push(...cornerObstacles);

    const chapterEdge = spec.chapter_card_position;
    const edgePanelRects = huds
      .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === chapterEdge)
      .map((hud) => hud.rect);
    const placeChapterCard = (chSize: { width: number; height: number }): Rect | null => {
      const x = Math.round((safeW - chSize.width) / 2);
      const underCard = (rect: Rect): boolean => rect.x < x + chSize.width && x < rect.x + rect.width;
      const inChapterHalf = (rect: Rect): boolean =>
        chapterEdge === "top" ? rect.y + rect.height / 2 < safeH / 2 : rect.y + rect.height / 2 >= safeH / 2;
      const edgeObstacles = resolvedColorLegend ? [...cornerObstacles, resolvedColorLegend.rect] : cornerObstacles;
      const anchors = [...edgePanelRects, ...edgeObstacles.filter((rect) => inChapterHalf(rect) && underCard(rect))];
      let y: number;
      if (chapterEdge === "top") {
        y = anchors.length > 0 ? Math.max(...anchors.map((rect) => rect.y + rect.height)) + 12 : EDGE_MARGIN;
      } else {
        y = anchors.length > 0 ? Math.min(...anchors.map((rect) => rect.y)) - 12 - chSize.height : safeH - EDGE_MARGIN - chSize.height;
      }
      const rect: Rect = { x, y, width: chSize.width, height: chSize.height };
      const insideFrame = rect.y >= EDGE_MARGIN && rect.y + rect.height <= safeH - EDGE_MARGIN;
      return insideFrame && !obstacles.some((obstacle) => rectsIntersect(rect, obstacle)) ? rect : null;
    };

    let chapterScale = Math.max(
      MIN_CHAPTER_CARD_SCALE,
      largestOverlayScale(chBase, spec.chapter_card_scale * frameFactor),
    );
    let chapterRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale));
    while (!chapterRect && chapterScale > MIN_CHAPTER_CARD_SCALE) {
      chapterScale = Math.max(MIN_CHAPTER_CARD_SCALE, roundScale(chapterScale * 0.9));
      chapterRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale));
    }
    chapterSlot = chapterRect ? { rect: chapterRect, scale: chapterScale } : null;
  }

  const photoStyle: PhotoCardStyle = spec.photo_card_style ?? "corner";
  const photoPosition: PhotoCardPosition = resolvePhotoCardPosition(spec.photo_card_position);
  const requestedPhotoScale = resolvePhotoCardScale(spec.photo_card_scale);
  const photoCardScale = largestOverlayScale(
    estimatePhotoCardSize(safeW, safeH, photoStyle, 1, 1),
    requestedPhotoScale,
  );
  const topHudRects = huds
    .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === "top")
    .map((hud) => hud.rect);
  const bottomHudRects = huds
    .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === "bottom")
    .map((hud) => hud.rect);
  const topFloor = Math.max(
    EDGE_MARGIN,
    ...topHudRects.map((rect) => rect.y + rect.height + PHOTO_CARD_EDGE_GAP),
  );
  const bottomCeil = Math.min(
    safeH - EDGE_MARGIN,
    ...bottomHudRects.map((rect) => rect.y - PHOTO_CARD_EDGE_GAP),
  );
  const markerClearanceSq = PHOTO_MARKER_CLEARANCE_PX * PHOTO_MARKER_CLEARANCE_PX;

  const placePhotoCard = (chapterRect: Rect | null): NonNullable<StageLayoutSolution["photoCard"]> => {
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    if (chapterRect) obstacles.push(chapterRect);
    obstacles.push(...cornerObstacles);

    const nonHudObstacles: Rect[] = [];
    if (resolvedColorLegend) nonHudObstacles.push(resolvedColorLegend.rect);
    if (chapterRect) nonHudObstacles.push(chapterRect);
    nonHudObstacles.push(...cornerObstacles);

    const hardObstacles: Rect[] = [...placedHudRects, ...cornerObstacles];
    const softObstacles: Rect[] = [];
    if (resolvedColorLegend) softObstacles.push(resolvedColorLegend.rect);
    if (chapterRect) softObstacles.push(chapterRect);

    let photoMarkerScreen: { x: number; y: number } | null = null;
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
        followCamera.opticalScale,
      );
      if (scr.visible) {
        photoMarkerScreen = { x: scr.x, y: scr.y };
      }
    } else if (
      input.markerScreen &&
      Number.isFinite(input.markerScreen.x) &&
      Number.isFinite(input.markerScreen.y)
    ) {
      photoMarkerScreen = { x: input.markerScreen.x, y: input.markerScreen.y };
    }

    const markerHits = (rect: Rect): boolean =>
      photoMarkerScreen !== null &&
      pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, rect) < markerClearanceSq;

    type PhotoCandidate = {
      corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
      rect: Rect;
    };
    type ExplicitPhotoPosition = Exclude<PhotoCardPosition, "auto">;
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
        if (photoMarkerScreen) {
          const dSq = pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, clamped);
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

    const resolveExplicit = (
      preferred: ExplicitPhotoPosition,
    ): { placement: NonNullable<StageLayoutSolution["photoCard"]>; valid: boolean } => {
      const [prefEdge, prefHoriz] = preferred.split("-") as ["top" | "bottom", "left" | "center" | "right"];
      const oppositeEdge: "top" | "bottom" = prefEdge === "top" ? "bottom" : "top";

      const scaleLadder: number[] = [];
      for (const mult of [1, 0.85, 0.7, 0.55]) {
        const candScale = Math.max(PHOTO_CARD_MIN_FITTED_SCALE, roundScale(photoCardScale * mult));
        if (!scaleLadder.includes(candScale)) {
          scaleLadder.push(candScale);
        }
      }

      const preferredXFor = (width: number): number => {
        const maxX = Math.max(EDGE_MARGIN, safeW - EDGE_MARGIN - width);
        if (prefHoriz === "left") return EDGE_MARGIN;
        if (prefHoriz === "center") return Math.max(EDGE_MARGIN, Math.min(maxX, Math.round((safeW - width) / 2)));
        return maxX;
      };

      const resolveYFor = (edge: "top" | "bottom", x: number, width: number, height: number): number => {
        const xOverlapping = nonHudObstacles.filter(
          (obs) =>
            obs.x < x + width + PHOTO_CARD_EDGE_GAP &&
            x < obs.x + obs.width + PHOTO_CARD_EDGE_GAP,
        );
        if (edge === "top") {
          const topObs = xOverlapping.filter((obs) => obs.y + obs.height / 2 < safeH / 2);
          return Math.max(
            topFloor,
            ...topObs.map((obs) => obs.y + obs.height + PHOTO_CARD_EDGE_GAP),
          );
        }
        const bottomObs = xOverlapping.filter((obs) => obs.y + obs.height / 2 >= safeH / 2);
        return (
          Math.min(
            bottomCeil,
            ...bottomObs.map((obs) => obs.y - PHOTO_CARD_EDGE_GAP),
          ) - height
        );
      };

      const isValidRect = (rect: Rect): boolean => {
        if (
          rect.x < EDGE_MARGIN ||
          rect.y < EDGE_MARGIN ||
          rect.x + rect.width > safeW - EDGE_MARGIN ||
          rect.y + rect.height > safeH - EDGE_MARGIN
        ) {
          return false;
        }
        if (rect.y < topFloor || rect.y + rect.height > bottomCeil) {
          return false;
        }
        if (obstacles.some((obs) => rectsIntersect(rect, obs, 10))) {
          return false;
        }
        if (markerHits(rect)) {
          return false;
        }
        return true;
      };

      const generated: Array<{ rect: Rect; scale: number }> = [];

      for (const edge of [prefEdge, oppositeEdge]) {
        for (const candScale of scaleLadder) {
          const card = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, candScale);
          const maxX = Math.max(EDGE_MARGIN, safeW - EDGE_MARGIN - card.width);
          const clampX = (rawX: number): number => Math.max(EDGE_MARGIN, Math.min(maxX, Math.round(rawX)));
          const prefX = preferredXFor(card.width);
          const rowY = edge === "top" ? topFloor : bottomCeil - card.height;

          const xSet = new Set<number>([
            clampX(EDGE_MARGIN),
            clampX(Math.round((safeW - card.width) / 2)),
            clampX(safeW - EDGE_MARGIN - card.width),
          ]);
          for (const obs of obstacles) {
            if (
              obs.y < rowY + card.height + PHOTO_CARD_EDGE_GAP &&
              rowY < obs.y + obs.height + PHOTO_CARD_EDGE_GAP
            ) {
              xSet.add(clampX(obs.x + obs.width + PHOTO_CARD_EDGE_GAP));
              xSet.add(clampX(obs.x - PHOTO_CARD_EDGE_GAP - card.width));
            }
          }
          if (photoMarkerScreen) {
            xSet.add(clampX(photoMarkerScreen.x + PHOTO_MARKER_CLEARANCE_PX));
            xSet.add(clampX(photoMarkerScreen.x - PHOTO_MARKER_CLEARANCE_PX - card.width));
          }

          const candidates = Array.from(xSet).map((x) => {
            const y = resolveYFor(edge, x, card.width, card.height);
            const rect: Rect = { x, y, width: card.width, height: card.height };
            const markerDistSq = photoMarkerScreen
              ? pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, rect)
              : 0;
            return { x, rect, markerDistSq };
          });

          candidates.sort((a, b) => {
            const dPref = Math.abs(a.x - prefX) - Math.abs(b.x - prefX);
            if (dPref !== 0) return dPref;
            if (b.markerDistSq !== a.markerDistSq) return b.markerDistSq - a.markerDistSq;
            return a.x - b.x;
          });

          for (const cand of candidates) {
            generated.push({ rect: cand.rect, scale: candScale });
            if (isValidRect(cand.rect)) {
              return {
                placement: {
                  corner: cornerLabel(cand.rect),
                  rect: cand.rect,
                  style: photoStyle,
                  scale: candScale,
                },
                valid: true,
              };
            }
          }
        }
      }

      const nominalCard = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, photoCardScale);
      const nominalX = preferredXFor(nominalCard.width);
      const nominalY = resolveYFor(prefEdge, nominalX, nominalCard.width, nominalCard.height);
      const nominalCenterX = nominalX + nominalCard.width / 2;
      const nominalCenterY = nominalY + nominalCard.height / 2;
      const centerDistSq = (rect: Rect): number => {
        const dx = rect.x + rect.width / 2 - nominalCenterX;
        const dy = rect.y + rect.height / 2 - nominalCenterY;
        return dx * dx + dy * dy;
      };

      for (const candScale of scaleLadder) {
        const card = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, candScale);
        const beside = rectsBeside(obstacles, card);
        let bestBeside: { rect: Rect; distSq: number } | null = null;
        for (const rect of beside) {
          generated.push({ rect, scale: candScale });
          if (!isValidRect(rect)) continue;
          const distSq = centerDistSq(rect);
          if (!bestBeside || distSq < bestBeside.distSq) {
            bestBeside = { rect, distSq };
          }
        }
        if (bestBeside) {
          return {
            placement: {
              corner: cornerLabel(bestBeside.rect),
              rect: bestBeside.rect,
              style: photoStyle,
              scale: candScale,
            },
            valid: true,
          };
        }
      }

      let bestFallback: {
        rect: Rect;
        scale: number;
        hardArea: number;
        markerHit: number;
        softArea: number;
        distSq: number;
      } | null = null;

      for (const entry of generated) {
        const clamped = clampRectToViewport(entry.rect, safeW, safeH, EDGE_MARGIN);
        let hardArea = 0;
        for (const obs of hardObstacles) {
          hardArea += rectIntersectionArea(clamped, obs);
        }
        const markerHit = markerHits(clamped) ? 1 : 0;
        let softArea = 0;
        for (const obs of softObstacles) {
          softArea += rectIntersectionArea(clamped, obs);
        }
        const distSq = centerDistSq(clamped);
        if (
          !bestFallback ||
          hardArea < bestFallback.hardArea ||
          (hardArea === bestFallback.hardArea &&
            (markerHit < bestFallback.markerHit ||
              (markerHit === bestFallback.markerHit &&
                (softArea < bestFallback.softArea ||
                  (softArea === bestFallback.softArea && distSq < bestFallback.distSq)))))
        ) {
          bestFallback = {
            rect: clamped,
            scale: entry.scale,
            hardArea,
            markerHit,
            softArea,
            distSq,
          };
        }
      }

      const fallbackRect =
        bestFallback?.rect ??
        clampRectToViewport(
          { x: nominalX, y: nominalY, width: nominalCard.width, height: nominalCard.height },
          safeW,
          safeH,
          EDGE_MARGIN,
        );
      const fallbackScale = bestFallback?.scale ?? photoCardScale;
      return {
        placement: {
          corner: cornerLabel(fallbackRect),
          rect: fallbackRect,
          style: photoStyle,
          scale: fallbackScale,
        },
        valid: false,
      };
    };

    if (photoPosition !== "auto") {
      return resolveExplicit(photoPosition).placement;
    }

    const placePhoto = (against: readonly Rect[]): { candidate: PhotoCandidate; score: number } => {
      let best = scoreCandidates(
        cornerCandidates(estimatePhotoCardSize(safeW, safeH, photoStyle, 1, photoCardScale)),
        against,
      );
      if (placedHudRects.length > 1 && hitsHud(best.candidate.rect)) {
        for (const shrink of [1, 0.85, 0.7]) {
          const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink, photoCardScale);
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
        const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink, photoCardScale);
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

    if (
      (photoCardScale !== 1 && (hitsFixed(best.candidate.rect) || markerHits(best.candidate.rect))) ||
      (input.markerScreen != null && markerHits(best.candidate.rect))
    ) {
      const escalated = resolveExplicit(best.candidate.corner);
      if (escalated.valid) {
        return escalated.placement;
      }
    }

    return { ...best.candidate, style: photoStyle, scale: photoCardScale };
  };
  let resolvedPhotoCard: StageLayoutSolution["photoCard"] = null;
  if (hasActivePhoto) {
    resolvedPhotoCard = placePhotoCard(chapterSlot?.rect ?? null);
    if (chapterSlot) {
      const photoRect = resolvedPhotoCard.rect;
      const hitsFixed = (rect: Rect): boolean =>
        [...placedHudRects, ...(resolvedColorLegend ? [resolvedColorLegend.rect] : []), ...cornerObstacles].some(
          (obstacle) => rectsIntersect(rect, obstacle),
        );
      let withoutChapter: ReturnType<typeof placePhotoCard> | null = null;
      let hideChapter = rectsIntersect(photoRect, chapterSlot.rect);
      if (!hideChapter && hitsFixed(photoRect)) {
        withoutChapter = placePhotoCard(null);
        hideChapter = !hitsFixed(withoutChapter.rect);
      }
      if (hideChapter) {
        chapterSlot = null;
        resolvedPhotoCard = withoutChapter ?? placePhotoCard(null);
      }
    }
  }
  resolvedChapterCard = activeChapter ? chapterSlot : null;

  const activeFinale =
    input.hasActiveFinalePoster ?? (spec.show_finale_poster && evaluated.progressRatio >= 0.999);
  const solvePoster = (): StageLayoutSolution["finalePoster"] => {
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
      return { rect: posterRect };
    }
    return null;
  };
  let resolvedFinalePoster = solvePoster();
  if (
    chapterSlot &&
    !resolvedChapterCard &&
    resolvedPhotoCard &&
    resolvedFinalePoster &&
    rectsIntersect(resolvedFinalePoster.rect, resolvedPhotoCard.rect)
  ) {
    resolvedPhotoCard = placePhotoCard(null);
    resolvedFinalePoster = solvePoster();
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
          followCamera.opticalScale,
        );
        if (scr.visible && isCalloutAnchorOnScreen(scr.x, scr.y)) {
          calloutTargets.push({
            id: c.id,
            screenX: scr.x,
            screenY: scr.y,
            summitName: c.summitName,
            elevLabel: formatElevation(c.summitElevM, spec.units),
            category: c.category,
          });
        }
      }
    }
  }

  if (calloutTargets.length > 0) {
    const BASE_CALLOUT_HEIGHT = 32;
    const ANCHOR_KEEPOUT_PENALTY = 240;
    const LEADER_CROSSING_PENALTY = 420;
    const calloutScale = resolveClimbCalloutScale(spec.climb_callout_scale);
    const pillH = Math.round(BASE_CALLOUT_HEIGHT * calloutScale);
    const staticGap = 6;
    const pillGap = Math.max(6, Math.round(8 * Math.min(1.5, calloutScale)));
    const staticObstacles: Rect[] = [];
    staticObstacles.push(...placedHudRects);
    if (resolvedColorLegend) staticObstacles.push(resolvedColorLegend.rect);
    if (resolvedPhotoCard) staticObstacles.push(resolvedPhotoCard.rect);
    if (resolvedChapterCard) staticObstacles.push(resolvedChapterCard.rect);
    if (resolvedFinalePoster) staticObstacles.push(resolvedFinalePoster.rect);
    staticObstacles.push(...cornerObstacles);

    const anchorKeepoutRadius = Math.max(8, Math.round(9 * Math.min(1.4, calloutScale)));
    const cardinalDirs: readonly [number, number][] = [
      [0, -1],
      [1, 0],
      [-1, 0],
      [0, 1],
    ];
    const radialDirs: readonly [number, number][] = [
      [0, -1],
      [1, 0],
      [-1, 0],
      [0, 1],
      [Math.SQRT1_2, -Math.SQRT1_2],
      [-Math.SQRT1_2, -Math.SQRT1_2],
      [Math.SQRT1_2, Math.SQRT1_2],
      [-Math.SQRT1_2, Math.SQRT1_2],
    ];
    const ringMultipliers = [1, 2, 3, 4];
    const maxGridLeaderLen = Math.max(240, Math.round(Math.min(safeW, safeH) * 0.65));

    const orderedTargets = calloutTargets
      .map((target, index) => ({
        target,
        index,
        rank: target.category ? CATEGORY_RANK[target.category] : 5,
      }))
      .sort((a, b) => a.rank - b.rank || a.index - b.index)
      .map((entry) => entry.target);

    const placedLeaders: { ax: number; ay: number; ex: number; ey: number }[] = [];

    const isValidCandidate = (cand: Rect): boolean => {
      for (const obs of staticObstacles) {
        if (rectsIntersect(cand, obs, staticGap)) {
          return false;
        }
      }
      for (const placed of resolvedClimbCallouts) {
        if (rectsIntersect(cand, placed.rect, pillGap)) {
          return false;
        }
      }
      return true;
    };

    const scoreCandidate = (
      cand: Rect,
      anchorX: number,
      anchorY: number,
      dirPenalty: number,
    ): { score: number; hasPenalty: boolean; edgeX: number; edgeY: number; leaderLen: number } => {
      const [edgeX, edgeY] = leaderEndpointForRect(cand, anchorX, anchorY);
      const leaderLen = Math.hypot(edgeX - anchorX, edgeY - anchorY);
      const centerDist = Math.hypot(
        cand.x + cand.width / 2 - anchorX,
        cand.y + cand.height / 2 - anchorY,
      );
      let score = leaderLen * 2.2 + centerDist * 0.45 + dirPenalty;
      let hasPenalty = false;
      for (const other of calloutTargets) {
        if (
          other.screenX >= cand.x - anchorKeepoutRadius &&
          other.screenX <= cand.x + cand.width + anchorKeepoutRadius &&
          other.screenY >= cand.y - anchorKeepoutRadius &&
          other.screenY <= cand.y + cand.height + anchorKeepoutRadius
        ) {
          score += ANCHOR_KEEPOUT_PENALTY;
          hasPenalty = true;
        }
      }
      for (const placed of placedLeaders) {
        if (
          segmentsProperlyIntersect(
            anchorX,
            anchorY,
            edgeX,
            edgeY,
            placed.ax,
            placed.ay,
            placed.ex,
            placed.ey,
          )
        ) {
          score += LEADER_CROSSING_PENALTY;
          hasPenalty = true;
        }
      }
      return { score, hasPenalty, edgeX, edgeY, leaderLen };
    };

    for (const target of orderedTargets) {
      const basePillW = target.summitName
        ? estimateClimbCalloutWidth(target.summitName, target.elevLabel ?? "")
        : CLIMB_CALLOUT_MIN_W;
      const pillW = Math.round(basePillW * calloutScale);
      if (pillW > safeW - EDGE_MARGIN * 2 || pillH > safeH - EDGE_MARGIN * 2) {
        continue;
      }

      const baseGap = Math.max(12, Math.round(12 * Math.min(1.5, calloutScale)));
      const ringStep = Math.max(pillH + pillGap, Math.round(28 * calloutScale));
      let chosenRect: Rect | null = null;
      let chosenEdgeX = target.screenX;
      let chosenEdgeY = target.screenY;
      let bestScore = Infinity;
      let bestHasPenalty = true;

      for (let dIdx = 0; dIdx < cardinalDirs.length; dIdx++) {
        const [dx, dy] = cardinalDirs[dIdx]!;
        const gap = dx !== 0 ? Math.round(14 * Math.min(1.5, calloutScale)) : baseGap;
        const rawX =
          target.screenX + dx * (gap + (dx !== 0 ? pillW / 2 : 0)) - pillW / 2;
        const rawY =
          target.screenY + dy * (gap + (dy !== 0 ? pillH / 2 : 0)) - pillH / 2;
        const cand = clampRectToViewport(
          {
            x: rawX,
            y: rawY,
            width: pillW,
            height: pillH,
          },
          safeW,
          safeH,
          EDGE_MARGIN,
        );
        if (!isValidCandidate(cand)) {
          continue;
        }
        const evaluated = scoreCandidate(cand, target.screenX, target.screenY, dIdx * 3);
        if (evaluated.score < bestScore) {
          bestScore = evaluated.score;
          bestHasPenalty = evaluated.hasPenalty;
          chosenRect = cand;
          chosenEdgeX = evaluated.edgeX;
          chosenEdgeY = evaluated.edgeY;
        }
      }

      if (!chosenRect || bestHasPenalty) {
        for (let rIdx = 0; rIdx < ringMultipliers.length; rIdx++) {
          const ringRadius = baseGap + ringMultipliers[rIdx]! * ringStep;
          let foundCleanInRing = false;
          for (let dIdx = 0; dIdx < radialDirs.length; dIdx++) {
            const [dx, dy] = radialDirs[dIdx]!;
            const rawX =
              target.screenX +
              dx * (ringRadius + (Math.abs(dx) > 1e-4 ? pillW / 2 : 0)) -
              pillW / 2;
            const rawY =
              target.screenY +
              dy * (ringRadius + (Math.abs(dy) > 1e-4 ? pillH / 2 : 0)) -
              pillH / 2;
            const cand = clampRectToViewport(
              {
                x: rawX,
                y: rawY,
                width: pillW,
                height: pillH,
              },
              safeW,
              safeH,
              EDGE_MARGIN,
            );
            if (!isValidCandidate(cand)) {
              continue;
            }
            const evaluated = scoreCandidate(
              cand,
              target.screenX,
              target.screenY,
              dIdx * 3 + (rIdx + 1) * 6,
            );
            if (!evaluated.hasPenalty) {
              foundCleanInRing = true;
            }
            if (evaluated.score < bestScore) {
              bestScore = evaluated.score;
              chosenRect = cand;
              chosenEdgeX = evaluated.edgeX;
              chosenEdgeY = evaluated.edgeY;
            }
          }
          if (foundCleanInRing) {
            break;
          }
        }
      }

      if (!chosenRect) {
        const usableW = safeW - EDGE_MARGIN * 2 - pillW;
        const usableH = safeH - EDGE_MARGIN * 2 - pillH;
        const gridCols =
          usableW <= 0
            ? 1
            : Math.min(4, Math.max(usableW >= 32 ? 3 : 2, Math.floor(usableW / Math.max(60, pillW)) + 1));
        const gridRows =
          usableH <= 0
            ? 1
            : Math.min(
                5,
                Math.max(usableH >= 32 ? 3 : 2, Math.floor(usableH / Math.max(44, pillH + pillGap)) + 1),
              );
        for (let gy = 0; gy < gridRows; gy++) {
          const y =
            gridRows === 1
              ? EDGE_MARGIN
              : Math.round(EDGE_MARGIN + (usableH * gy) / (gridRows - 1));
          for (let gx = 0; gx < gridCols; gx++) {
            const x =
              gridCols === 1
                ? EDGE_MARGIN
                : Math.round(EDGE_MARGIN + (usableW * gx) / (gridCols - 1));
            const cand: Rect = { x, y, width: pillW, height: pillH };
            if (!isValidCandidate(cand)) {
              continue;
            }
            const evaluated = scoreCandidate(cand, target.screenX, target.screenY, 80);
            if (evaluated.leaderLen > maxGridLeaderLen) {
              continue;
            }
            if (evaluated.score < bestScore) {
              bestScore = evaluated.score;
              chosenRect = cand;
              chosenEdgeX = evaluated.edgeX;
              chosenEdgeY = evaluated.edgeY;
            }
          }
        }
      }

      if (chosenRect) {
        resolvedClimbCallouts.push({
          id: target.id,
          rect: chosenRect,
          anchorX: target.screenX,
          anchorY: target.screenY,
          scale: calloutScale,
        });
        placedLeaders.push({
          ax: target.screenX,
          ay: target.screenY,
          ex: chosenEdgeX,
          ey: chosenEdgeY,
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
