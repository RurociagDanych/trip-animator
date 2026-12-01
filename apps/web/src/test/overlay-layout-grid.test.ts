import { describe, expect, it } from "vitest";
import { RESOLUTION_PRESETS, type PanelPosition } from "../lib/api/types";
import { MIN_CHAPTER_CARD_SCALE } from "../lib/geo/layout";
import {
  LONG_MAP_CREDITS,
  SHORT_MAP_CREDITS,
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
const GRID_TIMEOUT_MS = 30_000;
const GRID_MAP_CREDITS = [SHORT_MAP_CREDITS, LONG_MAP_CREDITS];
// The poster never shrinks (owner decision), so on 720x720 and 720x900 with two panels and a
// reserved map credit it can have no free place. This grid runs each credit text once; the
// ceiling is the sum of the two texts. Measured per credit text against the same grid without a
// credit: 1,864 (short text) and 1,952 (long text) overlaps with panels, photo cards or the
// color legend, against 1,144 without a credit (panels and photo cards, 720x720 only).
const MAX_POSTER_OVERLAPS = 3_816;
// Hidden counts per credit text against the same grid without a credit (4,034 charts and 7,016
// chapter cards): short text 4,046 and 7,534, long text 4,328 and 8,385. The ceilings below are
// the sums over both texts. A rise means the solver dropped a free position and hides instead.
const MAX_HIDDEN_ELEVATIONS = 8_374;
const MAX_HIDDEN_CHAPTER_CARDS = 15_919;

interface GridFindings {
  scenarios: number;
  outside: string[];
  overlaps: string[];
  mapCreditMissing: string[];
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
    mapCreditMissing: [],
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
                  for (const finale of [false, true])
                    for (const mapCredits of GRID_MAP_CREDITS) {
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
                        mapCredits,
                      };
                      findings.scenarios++;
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
      RESOLUTION_PRESETS.length * 4 * 5 * GRID_ELEVATION_SCALES.length * GRID_CHAPTER_SCALES.length * 2 ** 5 * GRID_MAP_CREDITS.length,
    );
  }, GRID_TIMEOUT_MS);

  it("keeps every drawn overlay inside the frame", () => {
    expectNone(solveGrid().outside);
  });

  it("never lets the elevation chart or chapter card intersect another drawn rect", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => /elevation|chapterCard/.test(overlap)));
  });

  it("never lets two drawn rects intersect unless a finale poster has no free place", () => {
    expectNone(solveGrid().overlaps.filter((overlap) => !overlap.includes("finalePoster")));
  });

  it("lets a finale poster without a free place overlap only panels, photo cards or the legend on 720x720 and 720x900", () => {
    const posterOverlaps = solveGrid().overlaps.filter((overlap) => overlap.includes("finalePoster"));
    expectNone(
      posterOverlaps.filter(
        (overlap) =>
          !/^720x(720|900)\|/.test(overlap) || !/: (panel\d|photoCard|colorLegend) x finalePoster$/.test(overlap),
      ),
    );
    expect(posterOverlaps.length).toBeLessThanOrEqual(MAX_POSTER_OVERLAPS);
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
