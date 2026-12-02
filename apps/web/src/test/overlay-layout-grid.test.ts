import { describe, expect, it } from "vitest";
import {
  RESOLUTION_PRESETS,
  createDefaultStatisticsPanelConfig,
  type ChapterCardPosition,
  type ElevationChartSide,
  type PanelPosition,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import {
  MIN_CHAPTER_CARD_SCALE,
  estimateStatisticsHudSize,
  hudShrinkCaps,
  weatherCaptionHeightUnscaledPx,
  type StageLayoutSolution,
} from "../lib/geo/layout";
import {
  LONG_MAP_CREDITS,
  SHORT_MAP_CREDITS,
  drawnRects,
  frameOf,
  insideFrame,
  overlappingPairs,
  scenarioLabel,
  scenarioPanelMetrics,
  solveScenario,
  type OverlayScenario,
  type ScenarioChart,
} from "./overlay-layout-scenarios";

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];
const CHART_SIDES: ElevationChartSide[] = ["left", "right"];
const GRID_CHART_SCALES = [0.5, 1, 1.5, 2];
const GRID_CHAPTER_SCALES = [0.5, 1, 2];
const GRID_CHAPTER_POSITIONS: ChapterCardPosition[] = ["top", "bottom"];
const GRID_TIMEOUT_MS = 30_000;
const GRID_MAP_CREDITS = [SHORT_MAP_CREDITS, LONG_MAP_CREDITS];
// The poster never shrinks (owner decision), so on 720x720 and 720x900 with two panels and a
// reserved map credit it can have no free place. Measured over this grid: 372 overlaps of the
// poster with panels, photo cards or the color legend per chapter card position, all in
// scenarios without a chart.
const MAX_POSTER_OVERLAPS_PER_POSITION = 372;
// Hidden chapter cards over this grid per chapter card position, measured separately for the
// scenarios without a chart and with one (of 221,184 scenarios with a chart and 30,720 without,
// per position). The card keeps a centered x and stacks on the panels, map credit, watermark and
// legend under it, so it is hidden when that stack leaves no room even at the minimum size; a rise
// means the solver hides the card in more cases than that. Split by position so a regression in
// one cannot hide behind an improvement in the other.
const MAX_HIDDEN_CHAPTER_CARDS: Record<ChapterCardPosition, { withChart: number; withoutChart: number }> = {
  top: { withChart: 6972, withoutChart: 674 },
  bottom: { withChart: 7252, withoutChart: 739 },
};

interface GridFindings {
  scenarios: number;
  withChart: number;
  shrunkChartPanels: number;
  outside: string[];
  overlaps: string[];
  mapCreditMissing: string[];
  chapterBelowFloor: string[];
  chapterResizedByPhoto: string[];
  panelSizeMismatch: string[];
  chartPanelOffEdge: string[];
  chartPanelMissing: string[];
  hiddenChapterCards: Record<ChapterCardPosition, { withChart: number; withoutChart: number }>;
}

let gridFindings: GridFindings | null = null;

function expectNone(findings: string[]): void {
  expect({ count: findings.length, first: findings.slice(0, 10) }).toEqual({ count: 0, first: [] });
}

function chartPlacements(firstPanel: PanelPosition, secondPanel: PanelPosition | null): (ScenarioChart | null)[] {
  const holders: ScenarioChart["panel"][] = [];
  if (firstPanel === "top" || firstPanel === "bottom") holders.push("first");
  if (secondPanel === "top" || secondPanel === "bottom") holders.push("second");
  const placements: (ScenarioChart | null)[] = [null];
  for (const panel of holders)
    for (const side of CHART_SIDES)
      for (const scale of GRID_CHART_SCALES) placements.push({ panel, side, scale });
  return placements;
}

function expectedScenarioCount(): number {
  let pairs = 0;
  for (const firstPanel of POSITIONS)
    for (const secondPanel of [null, ...POSITIONS]) pairs += chartPlacements(firstPanel, secondPanel).length;
  return RESOLUTION_PRESETS.length * pairs * GRID_CHAPTER_SCALES.length * GRID_CHAPTER_POSITIONS.length * 2 ** 5 * GRID_MAP_CREDITS.length;
}

interface ChartPanelCheck {
  offEdge: string[];
  sizeMismatch: string[];
  shrunk: boolean;
  placedScale: number;
}

/** Checks the placed panel that holds the chart against its edge slot and its size estimate. */
function checkChartPanel(scenario: OverlayScenario, layout: StageLayoutSolution, label: string): ChartPanelCheck | "missing" {
  const chart = scenario.chart!;
  const holderIndex = chart.panel === "first" ? 0 : 1;
  const placed = layout.huds[holderIndex];
  if (!placed) return "missing";
  const { width, height } = scenario;
  const config: StatisticsPanelConfig = {
    ...createDefaultStatisticsPanelConfig(),
    position: chart.panel === "first" ? scenario.firstPanel : (scenario.secondPanel as PanelPosition),
    metrics: scenarioPanelMetrics(chart.panel, chart),
    elevation_chart: true,
    elevation_chart_side: chart.side,
    elevation_chart_scale: chart.scale,
  };
  const chip = holderIndex === 0;
  const unshrunk = estimateStatisticsHudSize(config, chip, width, height);
  const matchesEstimate = [Infinity, ...hudShrinkCaps(unshrunk.scale)].some((cap) => {
    const estimate = estimateStatisticsHudSize(config, chip, width, height, cap);
    return (
      placed.rect.width === estimate.width &&
      placed.rect.height === estimate.height &&
      placed.scale === estimate.scale &&
      placed.rows === estimate.rows
    );
  });
  return {
    offEdge: /^(top|bottom)-/.test(placed.slot) ? [] : [`${label}: ${placed.slot}`],
    sizeMismatch: matchesEstimate
      ? []
      : [`${label}: rect ${placed.rect.width}x${placed.rect.height} scale ${placed.scale} rows ${placed.rows}`],
    shrunk: placed.scale < unshrunk.scale,
    placedScale: placed.scale,
  };
}

function solveGrid(): GridFindings {
  if (gridFindings) return gridFindings;
  const findings: GridFindings = {
    scenarios: 0,
    withChart: 0,
    shrunkChartPanels: 0,
    outside: [],
    overlaps: [],
    mapCreditMissing: [],
    chapterBelowFloor: [],
    chapterResizedByPhoto: [],
    panelSizeMismatch: [],
    chartPanelOffEdge: [],
    chartPanelMissing: [],
    hiddenChapterCards: { top: { withChart: 0, withoutChart: 0 }, bottom: { withChart: 0, withoutChart: 0 } },
  };
  for (const preset of RESOLUTION_PRESETS) {
    const { width, height } = frameOf(preset);
    for (const firstPanel of POSITIONS)
      for (const secondPanel of [null, ...POSITIONS])
        for (const chart of chartPlacements(firstPanel, secondPanel))
          for (const chapterCardScale of GRID_CHAPTER_SCALES)
            for (const chapterCardPosition of GRID_CHAPTER_POSITIONS)
              for (const watermark of [false, true])
                for (const colorLegend of [false, true])
                  for (const followCamera of [false, true])
                    for (const finale of [false, true])
                      for (const mapCredits of GRID_MAP_CREDITS) {
                        const chapterScales: (number | null)[] = [];
                        for (const photo of [false, true]) {
                          const scenario: OverlayScenario = {
                            width,
                            height,
                            firstPanel,
                            secondPanel,
                            chart,
                            chapterCard: true,
                            watermark,
                            chapterCardScale,
                            chapterCardPosition,
                            photo,
                            finale,
                            colorLegend,
                            followCamera,
                            mapCredits,
                          };
                          findings.scenarios++;
                          if (chart) findings.withChart++;
                          const layout = solveScenario(scenario);
                          const label = scenarioLabel(scenario);
                          for (const [name, rect] of drawnRects(layout)) {
                            if (!insideFrame(rect, width, height)) findings.outside.push(`${label}: ${name}`);
                          }
                          if (!layout.mapCreditRect) findings.mapCreditMissing.push(label);
                          for (const pair of overlappingPairs(layout)) findings.overlaps.push(`${label}: ${pair}`);
                          if (layout.chapterCard && layout.chapterCard.scale < MIN_CHAPTER_CARD_SCALE) {
                            findings.chapterBelowFloor.push(`${label}: ${layout.chapterCard.scale}`);
                          }
                          if (!layout.chapterCard) {
                            findings.hiddenChapterCards[chapterCardPosition][chart ? "withChart" : "withoutChart"]++;
                          }
                          chapterScales.push(layout.chapterCard?.scale ?? null);
                          if (chart) {
                            const check = checkChartPanel(scenario, layout, label);
                            if (check === "missing") findings.chartPanelMissing.push(label);
                            else {
                              findings.chartPanelOffEdge.push(...check.offEdge);
                              findings.panelSizeMismatch.push(...check.sizeMismatch);
                              if (check.shrunk) findings.shrunkChartPanels++;
                            }
                          }
                        }
                        const [withoutPhoto, withPhoto] = chapterScales;
                        if (withoutPhoto != null && withPhoto != null && withoutPhoto !== withPhoto) {
                          findings.chapterResizedByPhoto.push(
                            `${preset}|${firstPanel}|${secondPanel ?? "-"}|${chart ? `chart ${chart.panel} ${chart.side} ${chart.scale}` : "no chart"}|chapter ${chapterCardScale} ${chapterCardPosition}: ${withoutPhoto} -> ${withPhoto}`,
                          );
                        }
                      }
  }
  gridFindings = findings;
  return findings;
}

describe("exhaustive overlay grid over every export resolution", () => {
  it("solves every combination of the grid", () => {
    expect(solveGrid().scenarios).toBe(expectedScenarioCount());
  }, GRID_TIMEOUT_MS);

  it("covers the chart in a top or bottom panel on both sides at chart sizes 0.5, 1, 1.5 and 2", () => {
    const placements = new Set<string>();
    for (const firstPanel of POSITIONS)
      for (const secondPanel of [null, ...POSITIONS])
        for (const chart of chartPlacements(firstPanel, secondPanel)) {
          if (!chart) continue;
          const holder = chart.panel === "first" ? firstPanel : secondPanel;
          placements.add(`${holder}|${chart.side}|${chart.scale}`);
        }
    expect([...placements].sort()).toEqual(
      ["top", "bottom"].flatMap((holder) =>
        CHART_SIDES.flatMap((side) => GRID_CHART_SCALES.map((scale) => `${holder}|${side}|${scale}`)),
      ).sort(),
    );
    expect(solveGrid().withChart).toBeGreaterThan(solveGrid().scenarios / 2);
  });

  it("keeps every drawn overlay inside the frame", () => {
    expectNone(solveGrid().outside);
  });

  it("never lets the chapter card intersect another drawn rect", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => /chapterCard/.test(overlap)));
  });

  it("never lets two drawn rects intersect unless a finale poster has no free place", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => !overlap.includes("finalePoster")));
  });

  it("lets a finale poster without a free place overlap only panels, photo cards or the legend on 720x720 and 720x900", () => {
    const posterOverlaps = solveGrid().overlaps.filter((overlap) => overlap.includes("finalePoster"));
    expectNone(posterOverlaps.filter((overlap) => !overlap.includes("|no chart|")));
    for (const position of GRID_CHAPTER_POSITIONS) {
      const count = posterOverlaps.filter((overlap) => new RegExp(`\\|chapter [\\d.]+ ${position}\\|`).test(overlap)).length;
      expect(count, `poster overlaps with the ${position} card`).toBeLessThanOrEqual(MAX_POSTER_OVERLAPS_PER_POSITION);
    }
    expectNone(
      posterOverlaps.filter(
        (overlap) =>
          !/^720x(720|900)\|/.test(overlap) || !/: (panel\d|photoCard|colorLegend) x finalePoster$/.test(overlap),
      ),
    );
  });

  it("reserves the map credit in every scenario", () => {
    expectNone(solveGrid().mapCreditMissing);
  });

  it("never lets any drawn overlay touch the map credit", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => overlap.includes("mapCredit")));
  });

  it("never draws the chapter card below 0.6", () => {
    expectNone(solveGrid().chapterBelowFloor);
  });

  it("always draws the panel that holds the chart, on the top or bottom edge", () => {
    expectNone(solveGrid().chartPanelMissing);
    expectNone(solveGrid().chartPanelOffEdge);
  });

  it("places a panel with the chart at exactly the estimated size", () => {
    expectNone(solveGrid().panelSizeMismatch);
  });

  it.each(GRID_CHAPTER_POSITIONS)("hides the %s chapter card no more often than measured", (position) => {
    const { withChart, withoutChart } = solveGrid().hiddenChapterCards[position];
    const caps = MAX_HIDDEN_CHAPTER_CARDS[position];
    expect(withChart).toBeLessThanOrEqual(caps.withChart);
    expect(withoutChart).toBeLessThanOrEqual(caps.withoutChart);
  });

  it("keeps the chapter card size when only the photo card changes", () => {
    expectNone(solveGrid().chapterResizedByPhoto);
  });
});

describe("photo card stability while the chapter card fades", () => {
  it("never moves the photo card between a visible and a hidden chapter card", () => {
    const moved: string[] = [];
    let scenarios = 0;
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const firstPanel of POSITIONS)
        for (const secondPanel of [null, ...POSITIONS])
          for (const chapterCardPosition of GRID_CHAPTER_POSITIONS)
            for (const chapterCardScale of GRID_CHAPTER_SCALES)
              for (const finale of [false, true]) {
                const scenario: OverlayScenario = {
                  width,
                  height,
                  firstPanel,
                  secondPanel,
                  chapterCard: true,
                  watermark: false,
                  chapterCardScale,
                  chapterCardPosition,
                  photo: true,
                  finale,
                  mapCredits: SHORT_MAP_CREDITS,
                };
                scenarios++;
                const shown = solveScenario(scenario).photoCard?.rect;
                const hidden = solveScenario({ ...scenario, chapterCardActive: false }).photoCard?.rect;
                if (JSON.stringify(shown) !== JSON.stringify(hidden)) moved.push(scenarioLabel(scenario));
              }
    }
    expect(scenarios).toBeGreaterThan(1800);
    expectNone(moved);
  });
});

describe("overlay grid with a weather metric in the panel that holds the chart", () => {
  function solveWeatherGrid() {
    const findings = { scenarios: 0, outside: [] as string[], overlaps: [] as string[], panel: [] as string[] };
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const firstPanel of POSITIONS)
        for (const secondPanel of [null, ...POSITIONS])
          for (const placement of chartPlacements(firstPanel, secondPanel)) {
            if (!placement) continue;
            for (const chapterCardScale of GRID_CHAPTER_SCALES)
              for (const watermark of [false, true])
                for (const photo of [false, true])
                  for (const mapCredits of GRID_MAP_CREDITS) {
                    const scenario: OverlayScenario = {
                      width,
                      height,
                      firstPanel,
                      secondPanel,
                      chart: { ...placement, weather: true },
                      chapterCard: true,
                      watermark,
                      chapterCardScale,
                      photo,
                      mapCredits,
                    };
                    findings.scenarios++;
                    const layout = solveScenario(scenario);
                    const label = scenarioLabel(scenario);
                    for (const [name, rect] of drawnRects(layout)) {
                      if (!insideFrame(rect, width, height)) findings.outside.push(`${label}: ${name}`);
                    }
                    for (const pair of overlappingPairs(layout)) findings.overlaps.push(`${label}: ${pair}`);
                    const check = checkChartPanel(scenario, layout, label);
                    if (check === "missing") {
                      findings.panel.push(`${label}: missing`);
                      continue;
                    }
                    findings.panel.push(...check.offEdge, ...check.sizeMismatch);
                    const placed = layout.huds[placement.panel === "first" ? 0 : 1]!;
                    const boxH = placed.rect.height / check.placedScale - weatherCaptionHeightUnscaledPx(check.placedScale);
                    const chartH = Math.round(84 * placement.scale) + 2;
                    if (boxH < chartH) findings.panel.push(`${label}: box ${boxH} below chart ${chartH}`);
                  }
          }
    }
    return findings;
  }

  it("keeps the panel, its chart and its caption slot inside the frame and clear of every overlay", () => {
    const findings = solveWeatherGrid();
    expect(findings.scenarios).toBeGreaterThan(20_000);
    expectNone(findings.outside);
    expectNone(findings.overlaps);
    expectNone(findings.panel);
  }, GRID_TIMEOUT_MS);
});
