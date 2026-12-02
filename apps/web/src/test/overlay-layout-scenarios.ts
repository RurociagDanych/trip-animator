import {
  type RESOLUTION_PRESETS,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type ChapterCardPosition,
  type ElevationChartSide,
  type PanelPosition,
  type StatisticMetric,
} from "../lib/api/types";
import { parseResolutionPreset } from "../lib/geo/format";
import { buildMapAttributionCredits } from "../lib/geo/map-attribution";
import {
  rectsIntersect,
  solveStageLayout,
  type ClimbCalloutTarget,
  type Rect,
  type StageLayoutSolution,
} from "../lib/geo/layout";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";

export const FIRST_PANEL_METRICS: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "speed",
  "elevation",
  "elapsed-time",
];
export const SECOND_PANEL_METRICS: StatisticMetric[] = ["grade", "hr", "distance-remaining"];
export const CHART_PANEL_WEATHER_METRICS: StatisticMetric[] = ["weather-temperature", "weather-wind"];

function point(lon: number, lat: number, distM: number, elapsedS: number): TimelinePoint {
  return {
    lat,
    lon,
    lonUnwrapped: lon,
    elevM: 1200,
    cumDistM: distM,
    globalDistM: distM,
    speedMps: 6,
    gradePct: 1,
    elapsedS,
    globalElapsedS: elapsedS,
    tsUtcMs: 1_750_000_000_000 + elapsedS * 1000,
    segmentIdx: 0,
  };
}

export const SCENARIO_STAGE: TimelineStage = {
  id: "stage-overlay-scenario",
  name: "Overlay Scenario Stage",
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
  points: [point(0.45, 0.21, 0, 0), point(0.71, 0.35, 15_000, 1500)],
};

export interface ScenarioChart {
  panel: "first" | "second";
  side: ElevationChartSide;
  scale: number;
  /** Adds `CHART_PANEL_WEATHER_METRICS` to the panel that holds the chart. */
  weather?: boolean;
}

/** Metrics of the first or second scenario panel, including the weather metrics of a chart. */
export function scenarioPanelMetrics(panel: ScenarioChart["panel"], chart?: ScenarioChart | null): StatisticMetric[] {
  const metrics = panel === "first" ? FIRST_PANEL_METRICS : SECOND_PANEL_METRICS;
  return chart?.weather && chart.panel === panel ? [...metrics, ...CHART_PANEL_WEATHER_METRICS] : metrics;
}

export interface OverlayScenario {
  width: number;
  height: number;
  firstPanel: PanelPosition;
  secondPanel: PanelPosition | null;
  /** Panel that holds the Elevation Chart; absent or null leaves the chart off. */
  chart?: ScenarioChart | null;
  chapterCard: boolean;
  /** Overrides whether the card is fading in; defaults to `chapterCard`. */
  chapterCardActive?: boolean;
  watermark: boolean;
  chapterCardScale?: number;
  chapterCardPosition?: ChapterCardPosition;
  photo?: boolean;
  finale?: boolean;
  colorLegend?: boolean;
  followCamera?: boolean;
  mapCredits?: readonly string[];
  climbCalloutTargets?: readonly ClimbCalloutTarget[];
}

export const SHORT_MAP_CREDITS = buildMapAttributionCredits("liberty");
export const LONG_MAP_CREDITS = buildMapAttributionCredits("satellite-hybrid", "2026-11-30");

export function scenarioKey(s: OverlayScenario): string {
  return [
    `${s.width}x${s.height}`,
    s.firstPanel,
    s.secondPanel ?? "none",
    "-",
    s.chapterCard ? "chapter" : "-",
    s.watermark ? "wm" : "-",
  ].join("|");
}

export function solveScenario(s: OverlayScenario): StageLayoutSolution {
  const spec = createDefaultRenderSpecV2();
  spec.camera_mode = s.followCamera ? "follow-marker" : "fit-track";
  spec.show_finale_poster = s.finale ?? false;
  if (s.colorLegend) spec.color_by = "speed";
  spec.show_chapter_cards = s.chapterCard;
  if (s.chapterCardScale !== undefined) spec.chapter_card_scale = s.chapterCardScale;
  if (s.chapterCardPosition !== undefined) spec.chapter_card_position = s.chapterCardPosition;
  const first = createDefaultStatisticsPanelConfig();
  first.position = s.firstPanel;
  first.metrics = scenarioPanelMetrics("first", s.chart);
  spec.statistics_panels = [first];
  if (s.secondPanel) {
    const second = createDefaultStatisticsPanelConfig();
    second.position = s.secondPanel;
    second.metrics = scenarioPanelMetrics("second", s.chart);
    spec.statistics_panels.push(second);
  }
  if (s.chart) {
    const holder = spec.statistics_panels[s.chart.panel === "first" ? 0 : 1];
    if (!holder) throw new Error(`scenario has no ${s.chart.panel} panel`);
    holder.elevation_chart = true;
    holder.elevation_chart_side = s.chart.side;
    holder.elevation_chart_scale = s.chart.scale;
  }
  const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
  return solveStageLayout({
    stages: [SCENARIO_STAGE],
    spec,
    evaluated,
    viewportW: s.width,
    viewportH: s.height,
    isPreview: s.watermark,
    hasActivePhoto: s.photo ?? false,
    hasActiveChapterCard: s.chapterCardActive ?? s.chapterCard,
    hasActiveFinalePoster: s.finale ?? false,
    mapCredits: s.mapCredits,
    climbCalloutTargets: s.climbCalloutTargets,
    followCamera: s.followCamera
      ? { center: [0.58, 0.28], zoom: 11, pitch: 30, bearing: 10 }
      : undefined,
  });
}

export function solvedRects(layout: StageLayoutSolution): Record<string, Rect | null> {
  return {
    hud0: layout.huds[0]?.rect ?? null,
    hud1: layout.huds[1]?.rect ?? null,
    chapterCard: layout.chapterCard?.rect ?? null,
    watermark: layout.watermarkRect,
  };
}

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];

export function landscapeScenarios(): OverlayScenario[] {
  const out: OverlayScenario[] = [];
  for (const [width, height] of [
    [1920, 1080],
    [1280, 720],
  ] as const) {
    for (const firstPanel of POSITIONS) {
      for (const secondPanel of [null, ...POSITIONS]) {
        for (const chapterCard of [false, true]) {
          for (const watermark of [false, true]) {
            out.push({ width, height, firstPanel, secondPanel, chapterCard, watermark });
          }
        }
      }
    }
  }
  return out;
}

export function frameOf(preset: (typeof RESOLUTION_PRESETS)[number]): { width: number; height: number } {
  const parsed = parseResolutionPreset(preset);
  if (!parsed) throw new Error(`bad preset ${preset}`);
  return parsed;
}

export function insideFrame(rect: Rect, width: number, height: number): boolean {
  return rect.x >= 0 && rect.y >= 0 && rect.x + rect.width <= width && rect.y + rect.height <= height;
}

export function drawnRects(layout: StageLayoutSolution): [string, Rect][] {
  const rects: [string, Rect][] = [];
  layout.huds.forEach((hud, index) => {
    if (hud) rects.push([`panel${index}`, hud.rect]);
  });
  const add = (name: string, rect: Rect | null | undefined) => {
    if (rect) rects.push([name, rect]);
  };
  add("chapterCard", layout.chapterCard?.rect);
  add("photoCard", layout.photoCard?.rect);
  add("colorLegend", layout.colorLegend?.rect);
  add("finalePoster", layout.finalePoster?.rect);
  layout.climbCallouts.forEach((callout, index) => add(`climbCallout${index}`, callout.rect));
  add("watermark", layout.watermarkRect);
  add("mapCredit", layout.mapCreditRect);
  return rects;
}

export function overlappingPairs(layout: StageLayoutSolution): string[] {
  const rects = drawnRects(layout);
  const pairs: string[] = [];
  for (let i = 0; i < rects.length; i++) {
    for (let j = i + 1; j < rects.length; j++) {
      if (rectsIntersect(rects[i]![1], rects[j]![1])) pairs.push(`${rects[i]![0]} x ${rects[j]![0]}`);
    }
  }
  return pairs;
}

export function scenarioLabel(s: OverlayScenario): string {
  return [
    `${s.width}x${s.height}`,
    s.firstPanel,
    s.secondPanel ?? "-",
    s.chart ? `chart ${s.chart.panel} ${s.chart.side} ${s.chart.scale}${s.chart.weather ? " weather" : ""}` : "no chart",
    `chapter ${s.chapterCardScale} ${s.chapterCardPosition ?? "bottom"}`,
    s.watermark ? "wm" : "-",
    s.photo ? "photo" : "-",
    s.colorLegend ? "legend" : "-",
    s.followCamera ? "follow" : "fit",
    s.finale ? "finale" : "-",
    s.mapCredits === LONG_MAP_CREDITS ? "credit long" : s.mapCredits ? "credit short" : "no credit",
  ].join("|");
}
