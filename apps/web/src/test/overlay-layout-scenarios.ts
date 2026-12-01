import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type StatisticMetric,
} from "../lib/api/types";
import { solveStageLayout, type Rect, type StageLayoutSolution } from "../lib/geo/layout";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";

const FIRST_PANEL_METRICS: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "speed",
  "elevation",
  "elapsed-time",
];
const SECOND_PANEL_METRICS: StatisticMetric[] = ["grade", "hr", "distance-remaining"];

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

export interface OverlayScenario {
  width: number;
  height: number;
  firstPanel: PanelPosition;
  secondPanel: PanelPosition | null;
  elevation: boolean;
  chapterCard: boolean;
  watermark: boolean;
  elevationScale?: number;
  chapterCardScale?: number;
}

export function scenarioKey(s: OverlayScenario): string {
  return [
    `${s.width}x${s.height}`,
    s.firstPanel,
    s.secondPanel ?? "none",
    s.elevation ? "elev" : "-",
    s.chapterCard ? "chapter" : "-",
    s.watermark ? "wm" : "-",
  ].join("|");
}

export function solveScenario(s: OverlayScenario): StageLayoutSolution {
  const spec = createDefaultRenderSpecV2();
  spec.camera_mode = "fit-track";
  spec.elevation_chart_overlay = s.elevation;
  spec.show_chapter_cards = s.chapterCard;
  if (s.elevationScale !== undefined) spec.elevation_chart_scale = s.elevationScale;
  if (s.chapterCardScale !== undefined) spec.chapter_card_scale = s.chapterCardScale;
  const first = createDefaultStatisticsPanelConfig();
  first.position = s.firstPanel;
  first.metrics = FIRST_PANEL_METRICS;
  spec.statistics_panels = [first];
  if (s.secondPanel) {
    const second = createDefaultStatisticsPanelConfig();
    second.position = s.secondPanel;
    second.metrics = SECOND_PANEL_METRICS;
    spec.statistics_panels.push(second);
  }
  const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
  return solveStageLayout({
    stages: [SCENARIO_STAGE],
    spec,
    evaluated,
    viewportW: s.width,
    viewportH: s.height,
    isPreview: s.watermark,
    hasActivePhoto: false,
    hasActiveChapterCard: s.chapterCard,
  });
}

export function solvedRects(layout: StageLayoutSolution): Record<string, Rect | null> {
  return {
    hud0: layout.huds[0]?.rect ?? null,
    hud1: layout.huds[1]?.rect ?? null,
    elevation: layout.elevation?.rect ?? null,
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
        for (const elevation of [false, true]) {
          for (const chapterCard of [false, true]) {
            for (const watermark of [false, true]) {
              out.push({ width, height, firstPanel, secondPanel, elevation, chapterCard, watermark });
            }
          }
        }
      }
    }
  }
  return out;
}
