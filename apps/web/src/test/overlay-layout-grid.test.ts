import { describe, expect, it } from "vitest";
import { RESOLUTION_PRESETS, type PanelPosition } from "../lib/api/types";
import { MIN_CHAPTER_CARD_SCALE } from "../lib/geo/layout";
import {
  drawnRects,
  frameOf,
  insideFrame,
  overlappingPairs,
  scenarioLabel,
  solveScenario,
  type OverlayScenario,
} from "./overlay-layout-scenarios";

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];
const GRID_ELEVATION_SCALES = [0.5, 1, 1.5, 1.7, 2];
const GRID_CHAPTER_SCALES = [0.5, 1, 1.5, 2];
// The poster never shrinks (owner decision), so on 720x720 with two 1.6x panels it can have no
// free place. Measured on this grid: 1,144 overlaps with panels or photo cards; origin/main had
// 12,160 on 720x720, 720x900 and 720x1280.
const MAX_POSTER_OVERLAPS = 1_144;
// Measured on this grid. A rise means the solver dropped a free position and hides instead.
const MAX_HIDDEN_ELEVATIONS = 4_034;
const MAX_HIDDEN_CHAPTER_CARDS = 7_016;

interface GridFindings {
  scenarios: number;
  outside: string[];
  overlaps: string[];
  chapterBelowFloor: string[];
  chapterResizedByPhoto: string[];
  elevationHiddenWithoutPoster: string[];
  hiddenElevations: number;
  hiddenChapterCards: number;
}

let gridFindings: GridFindings | null = null;

function expectNone(findings: string[]): void {
  expect({ count: findings.length, first: findings.slice(0, 10) }).toEqual({ count: 0, first: [] });
}

function solveGrid(): GridFindings {
  if (gridFindings) return gridFindings;
  const findings: GridFindings = {
    scenarios: 0,
    outside: [],
    overlaps: [],
    chapterBelowFloor: [],
    chapterResizedByPhoto: [],
    elevationHiddenWithoutPoster: [],
    hiddenElevations: 0,
    hiddenChapterCards: 0,
  };
  for (const preset of RESOLUTION_PRESETS) {
    const { width, height } = frameOf(preset);
    for (const firstPanel of POSITIONS)
      for (const secondPanel of [null, ...POSITIONS])
        for (const elevationScale of GRID_ELEVATION_SCALES)
          for (const chapterCardScale of GRID_CHAPTER_SCALES)
            for (const watermark of [false, true])
              for (const colorLegend of [false, true])
                for (const followCamera of [false, true])
                  for (const finale of [false, true]) {
                    const chapterScales: (number | null)[] = [];
                    for (const photo of [false, true]) {
                      const scenario: OverlayScenario = {
                        width,
                        height,
                        firstPanel,
                        secondPanel,
                        elevation: true,
                        chapterCard: true,
                        watermark,
                        elevationScale,
                        chapterCardScale,
                        photo,
                        finale,
                        colorLegend,
                        followCamera,
                      };
                      findings.scenarios++;
                      const layout = solveScenario(scenario);
                      const label = scenarioLabel(scenario);
                      for (const [name, rect] of drawnRects(layout)) {
                        if (!insideFrame(rect, width, height)) findings.outside.push(`${label}: ${name}`);
                      }
                      for (const pair of overlappingPairs(layout)) findings.overlaps.push(`${label}: ${pair}`);
                      if (layout.chapterCard && layout.chapterCard.scale < MIN_CHAPTER_CARD_SCALE) {
                        findings.chapterBelowFloor.push(`${label}: ${layout.chapterCard.scale}`);
                      }
                      if (!layout.elevation) {
                        findings.hiddenElevations++;
                        if (!finale) findings.elevationHiddenWithoutPoster.push(label);
                      }
                      if (!layout.chapterCard) findings.hiddenChapterCards++;
                      chapterScales.push(layout.chapterCard?.scale ?? null);
                    }
                    const [withoutPhoto, withPhoto] = chapterScales;
                    if (withoutPhoto != null && withPhoto != null && withoutPhoto !== withPhoto) {
                      findings.chapterResizedByPhoto.push(
                        `${preset}|${firstPanel}|${secondPanel ?? "-"}|elev ${elevationScale}|chapter ${chapterCardScale}: ${withoutPhoto} -> ${withPhoto}`,
                      );
                    }
                  }
  }
  gridFindings = findings;
  return findings;
}

describe("exhaustive overlay grid over every export resolution", () => {
  it("solves every combination of the grid", () => {
    expect(solveGrid().scenarios).toBe(
      RESOLUTION_PRESETS.length * 4 * 5 * GRID_ELEVATION_SCALES.length * GRID_CHAPTER_SCALES.length * 2 ** 5,
    );
  });

  it("keeps every drawn overlay inside the frame", () => {
    expectNone(solveGrid().outside);
  });

  it("never lets the elevation chart or chapter card intersect another drawn rect", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => /elevation|chapterCard/.test(overlap)));
  });

  it("never lets two drawn rects intersect unless a finale poster has no free place", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => !overlap.includes("finalePoster")));
  });

  it("lets a finale poster without a free place overlap only panels or photo cards on 720x720", () => {
    const posterOverlaps = solveGrid().overlaps.filter((overlap) => overlap.includes("finalePoster"));
    expectNone(
      posterOverlaps.filter(
        (overlap) => !overlap.startsWith("720x720|") || !/: (panel\d|photoCard) x finalePoster$/.test(overlap),
      ),
    );
    expect(posterOverlaps.length).toBeLessThanOrEqual(MAX_POSTER_OVERLAPS);
  });

  it("never draws the chapter card below 0.6", () => {
    expectNone(solveGrid().chapterBelowFloor);
  });

  it("never hides the elevation chart unless a finale poster covers it", () => {
    expectNone(solveGrid().elevationHiddenWithoutPoster);
  });

  it("hides the chart and chapter card no more often than measured", () => {
    const { hiddenElevations, hiddenChapterCards } = solveGrid();
    expect(hiddenElevations).toBeLessThanOrEqual(MAX_HIDDEN_ELEVATIONS);
    expect(hiddenChapterCards).toBeLessThanOrEqual(MAX_HIDDEN_CHAPTER_CARDS);
  });

  it("keeps the chapter card size when only the photo card changes", () => {
    expectNone(solveGrid().chapterResizedByPhoto);
  });
});
