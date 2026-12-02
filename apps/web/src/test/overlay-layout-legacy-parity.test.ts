import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  RESOLUTION_PRESETS,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { solveStageLayout } from "../lib/geo/layout";
import { evaluateTimeline } from "../lib/geo/timeline";
import { LONG_MAP_CREDITS, SCENARIO_STAGE, SHORT_MAP_CREDITS, frameOf } from "./overlay-layout-scenarios";

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];
const FIRST_METRICS: StatisticMetric[] = ["trip-day", "distance-travelled", "speed", "elevation", "elapsed-time"];
const SECOND_METRICS: StatisticMetric[] = ["grade", "hr", "distance-remaining"];
const WEATHER_METRICS: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "speed",
  "weather-wind",
  "weather-conditions",
  "elapsed-time",
];

type PanelVariant = "default" | "scaled" | "weather";
const PANEL_VARIANTS: PanelVariant[] = ["default", "scaled", "weather"];
const CHAPTER_CARDS: (number | null)[] = [null, 1, 2];
const CREDITS = [undefined, SHORT_MAP_CREDITS, LONG_MAP_CREDITS];

// Digest of every layout without a chart that the grid below solves, after the text-width
// calibration. A change here moves panels in existing projects.
const LEGACY_LAYOUT_SHA256 = "a4f0905dc0d909c83a8dba47c28e9371ff88410f4a65d5a608cc376e2af74f32";
const LEGACY_SCENARIO_COUNT = 138_240;

function panelFor(position: PanelPosition, metrics: StatisticMetric[], variant: PanelVariant): StatisticsPanelConfig {
  const panel = createDefaultStatisticsPanelConfig();
  panel.position = position;
  panel.metrics = variant === "weather" ? WEATHER_METRICS : metrics;
  if (variant === "scaled") {
    panel.scale = 2;
    panel.text_size = 32;
  }
  return panel;
}

function digestGrid(): { sha256: string; scenarios: number } {
  const hash = createHash("sha256");
  let scenarios = 0;
  for (const preset of RESOLUTION_PRESETS) {
    const { width, height } = frameOf(preset);
    for (const first of POSITIONS)
      for (const second of [null, ...POSITIONS])
        for (const variant of PANEL_VARIANTS)
          for (const chapterScale of CHAPTER_CARDS)
            for (const watermark of [false, true])
              for (const colorLegend of [false, true])
                for (const followCamera of [false, true])
                  for (const finale of [false, true])
                    for (const photo of [false, true])
                      for (const mapCredits of CREDITS) {
                        const spec = createDefaultRenderSpecV2();
                        spec.camera_mode = followCamera ? "follow-marker" : "fit-track";
                        spec.show_finale_poster = finale;
                        if (colorLegend) spec.color_by = "speed";
                        spec.show_chapter_cards = chapterScale !== null;
                        if (chapterScale !== null) spec.chapter_card_scale = chapterScale;
                        spec.statistics_panels = [panelFor(first, FIRST_METRICS, variant)];
                        if (second) spec.statistics_panels.push(panelFor(second, SECOND_METRICS, variant));
                        const layout = solveStageLayout({
                          stages: [SCENARIO_STAGE],
                          spec,
                          evaluated: evaluateTimeline([SCENARIO_STAGE], spec, 0.5),
                          viewportW: width,
                          viewportH: height,
                          isPreview: watermark,
                          hasActivePhoto: photo,
                          hasActiveChapterCard: chapterScale !== null,
                          hasActiveFinalePoster: finale,
                          mapCredits,
                          followCamera: followCamera
                            ? { center: [0.58, 0.28], zoom: 11, pitch: 30, bearing: 10 }
                            : undefined,
                        });
                        hash.update(
                          JSON.stringify([
                            layout.huds,
                            layout.colorLegend,
                            layout.photoCard,
                            layout.chapterCard,
                            layout.finalePoster,
                            layout.climbCallouts,
                            layout.watermarkRect,
                            layout.mapCreditRect,
                            layout.fitPadding,
                            layout.followPadding,
                          ]),
                        );
                        scenarios++;
                      }
  }
  return { sha256: hash.digest("hex"), scenarios };
}

describe("layouts of projects without an elevation chart", () => {
  it("solves the grid without a chart to the recorded digest", () => {
    expect(digestGrid()).toEqual({ sha256: LEGACY_LAYOUT_SHA256, scenarios: LEGACY_SCENARIO_COUNT });
  }, 60_000);
});
