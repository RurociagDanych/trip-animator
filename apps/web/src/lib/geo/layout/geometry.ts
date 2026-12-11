/** Rect math and map projection helpers for the stage layout. */
import {
  type StatisticsPanelConfig,
} from "../../api/types";
import {
  EDGE_MARGIN,
} from "./constants";
import {
  type Rect,
  type ScreenProjection,
  type ViewportPadding,
} from "./types";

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

export function segmentsProperlyIntersect(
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

export function roundToStep(value: number, step = 4): number {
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
