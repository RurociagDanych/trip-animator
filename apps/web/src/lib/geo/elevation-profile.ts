import type { EvaluatedTimelineState, TimelineStage } from "./timeline";

export interface ElevationProfile {
  fullPath: string;
  areaPath: string;
  progPath: string;
  progAreaPath: string;
  cursorX: number;
  cursorY: number;
  minElev: number;
  maxElev: number;
  currentElev: number | null;
  currentGradePct: number | null;
}

export const ELEVATION_PROFILE_VIEW_W = 240;
export const ELEVATION_PROFILE_VIEW_H = 54;
const PROFILE_TOP = 6;
const PROFILE_BOTTOM = 48;

/** Whole-trip elevation profile with the current position, or null with fewer than two samples. */
export function buildElevationProfile(
  stages: readonly TimelineStage[],
  evaluated: EvaluatedTimelineState,
): ElevationProfile | null {
  const pts: { dist: number; elev: number }[] = [];
  for (const s of stages) {
    for (const p of s.points) {
      if (p.elevM !== null) {
        pts.push({ dist: p.globalDistM, elev: p.elevM });
      }
    }
  }
  if (pts.length < 2) {
    return null;
  }
  const maxDist = Math.max(pts[pts.length - 1]!.dist, 1);
  let minE = Infinity;
  let maxE = -Infinity;
  for (const p of pts) {
    if (p.elev < minE) minE = p.elev;
    if (p.elev > maxE) maxE = p.elev;
  }
  const spanE = Math.max(maxE - minE, 10);

  const sampleStep = Math.max(1, Math.floor(pts.length / 120));
  const sampled = pts.filter((_, i) => i % sampleStep === 0 || i === pts.length - 1);

  const toXY = (dist: number, elev: number): [number, number] => {
    const x = (dist / maxDist) * ELEVATION_PROFILE_VIEW_W;
    const y = PROFILE_BOTTOM - ((elev - minE) / spanE) * (PROFILE_BOTTOM - PROFILE_TOP);
    return [x, y];
  };

  const toLinePath = (coords: [number, number][]) =>
    coords
      .map(([x, y], idx) => `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`)
      .join(" ");

  const toAreaPath = (coords: [number, number][]) => {
    if (coords.length < 2) return "";
    const first = coords[0]!;
    const last = coords[coords.length - 1]!;
    return `${toLinePath(coords)} L ${last[0].toFixed(1)} ${ELEVATION_PROFILE_VIEW_H} L ${first[0].toFixed(1)} ${ELEVATION_PROFILE_VIEW_H} Z`;
  };

  const fullCoords = sampled.map((p) => toXY(p.dist, p.elev));
  const cutoffDist = Math.min(maxDist, Math.max(0, evaluated.distanceTravelledM));
  const currentElev = evaluated.elevM ?? pts[0]!.elev;
  const [cursorX, cursorY] = toXY(cutoffDist, currentElev);

  const progCoords: [number, number][] = [];
  for (const p of sampled) {
    if (p.dist <= cutoffDist) {
      progCoords.push(toXY(p.dist, p.elev));
    }
  }
  if (progCoords.length >= 1) {
    progCoords.push([cursorX, cursorY]);
  }

  return {
    fullPath: toLinePath(fullCoords),
    areaPath: toAreaPath(fullCoords),
    progPath: progCoords.length >= 2 ? toLinePath(progCoords) : "",
    progAreaPath: progCoords.length >= 2 ? toAreaPath(progCoords) : "",
    cursorX,
    cursorY,
    minElev: minE,
    maxElev: maxE,
    currentElev: evaluated.elevM,
    currentGradePct: evaluated.gradePct,
  };
}

const CHART_HEADER_FONT_PX = 10;
const CHART_HEADER_MIN_FONT_PX = 7;
const CHART_HEADER_AVAILABLE_PX = 212;
const CHART_HEADER_CHROME_PX = 28;
const CHART_HEADER_MONO_ADVANCE_EM = 0.6;

/**
 * Font size of the chart header: 10 px, smaller when its labels would not fit the 212 px inside
 * the unscaled chart box. The header is monospaced, so the text width follows from the character
 * count; the 28 px of gaps and badge padding do not shrink with the font.
 */
export function elevationChartHeaderFontPx(labelChars: number): number {
  const textBudgetPx = CHART_HEADER_AVAILABLE_PX - CHART_HEADER_CHROME_PX;
  const fitted = Math.floor((textBudgetPx * 10) / (Math.max(1, labelChars) * CHART_HEADER_MONO_ADVANCE_EM)) / 10;
  return Math.max(CHART_HEADER_MIN_FONT_PX, Math.min(CHART_HEADER_FONT_PX, fitted));
}
