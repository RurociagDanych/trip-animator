import { describe, expect, it } from "vitest";
import { RESOLUTION_PRESETS, type PanelPosition } from "../lib/api/types";
import { estimateMapCreditRect, rectsIntersect } from "../lib/geo/layout";
import { formatMapAttributionCredits } from "../lib/geo/map-attribution";
import {
  LONG_MAP_CREDITS,
  SHORT_MAP_CREDITS,
  drawnRects,
  frameOf,
  insideFrame,
  solveScenario,
  type OverlayScenario,
} from "./overlay-layout-scenarios";

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];

const bottomPanel = (width: number, height: number, mapCredits?: readonly string[]): OverlayScenario => ({
  width,
  height,
  firstPanel: "bottom",
  secondPanel: null,
  chapterCard: false,
  watermark: false,
  mapCredits,
});

describe("estimateMapCreditRect", () => {
  it("is flush with the bottom-right corner of the frame", () => {
    const rect = estimateMapCreditRect(SHORT_MAP_CREDITS, 1080, 1920);
    expect(rect.x + rect.width).toBe(1080);
    expect(rect.y + rect.height).toBe(1920);
  });

  it("covers the widest Chromium rendering of each credit text at 10 px", () => {
    // Widths measured in Chromium with DejaVu Sans, the widest fallback measured on a dev host
    // (the render worker draws Noto Sans, which is narrower), plus the 16 px of horizontal padding.
    const measured: [readonly string[], number][] = [
      [SHORT_MAP_CREDITS, 340.4 + 16],
      [[...SHORT_MAP_CREDITS, "Marked Trails data: 2026-11-30"], 505.9 + 16],
      [[...SHORT_MAP_CREDITS, "Elevation: Mapzen Terrain Tiles"], 504.7 + 16],
      [LONG_MAP_CREDITS, 888.8 + 16],
    ];
    for (const [credits, width] of measured) {
      expect(formatMapAttributionCredits(credits)).toContain("© OpenStreetMap contributors");
      expect(estimateMapCreditRect(credits, 1920, 1080).width).toBeGreaterThanOrEqual(width);
    }
  });

  it("covers the two-line box Chromium draws for the longest credit at 720 px", () => {
    const rect = estimateMapCreditRect(LONG_MAP_CREDITS, 720, 1280);
    expect(rect.width).toBe(720);
    expect(rect.height).toBeGreaterThanOrEqual(36);
  });

  it("wraps onto more lines, never beyond the frame, when the text is wider than a narrow frame", () => {
    const oneLine = estimateMapCreditRect(SHORT_MAP_CREDITS, 1920, 1080);
    const wrapped = estimateMapCreditRect(LONG_MAP_CREDITS, 720, 1280);
    expect(wrapped.height).toBeGreaterThan(oneLine.height);
    expect(wrapped.x).toBeGreaterThanOrEqual(0);
    expect(wrapped.x + wrapped.width).toBe(720);
  });
});

describe("bottom statistics panel and the map credit", () => {
  it("moves a 1080x1920 bottom panel above the credit without resizing it", () => {
    const withoutCredit = solveScenario(bottomPanel(1080, 1920));
    const withCredit = solveScenario(bottomPanel(1080, 1920, SHORT_MAP_CREDITS));
    const before = withoutCredit.huds[0]!;
    const after = withCredit.huds[0]!;
    const credit = withCredit.mapCreditRect!;

    expect(rectsIntersect(before.rect, credit)).toBe(true);
    expect(rectsIntersect(after.rect, credit)).toBe(false);
    expect(after.rect.y + after.rect.height).toBeLessThanOrEqual(credit.y);
    expect(after.rect.x).toBe(before.rect.x);
    expect(after.rect.width).toBe(before.rect.width);
    expect(after.rect.height).toBe(before.rect.height);
    expect(after.scale).toBe(before.scale);
    expect(after.slot).toBe("bottom-center");
  });

  it("raises the camera bottom padding with the lifted panel", () => {
    const withoutCredit = solveScenario(bottomPanel(1080, 1920));
    const withCredit = solveScenario(bottomPanel(1080, 1920, SHORT_MAP_CREDITS));
    expect(withCredit.fitPadding.bottom).toBeGreaterThan(withoutCredit.fitPadding.bottom);
  });

  it("keeps a bottom panel clear of the credit at every export resolution", () => {
    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const credits of [SHORT_MAP_CREDITS, LONG_MAP_CREDITS]) {
        const layout = solveScenario(bottomPanel(width, height, credits));
        expect(rectsIntersect(layout.huds[0]!.rect, layout.mapCreditRect!), `${preset}`).toBe(false);
        expect(insideFrame(layout.huds[0]!.rect, width, height), `${preset}`).toBe(true);
      }
    }
  });

  it("reserves nothing when the caller passes no credit", () => {
    expect(solveScenario(bottomPanel(1080, 1920)).mapCreditRect).toBeNull();
  });
});

describe("16:9 layouts the credit never touched", () => {
  it("stay identical to the layout solved without a credit", () => {
    const changed: string[] = [];
    let compared = 0;
    for (const preset of ["1280x720", "1920x1080"] as const) {
      const { width, height } = frameOf(preset);
      for (const firstPanel of POSITIONS)
        for (const secondPanel of [null, ...POSITIONS])
          for (const chartScale of [null, 0.5, 2])
            for (const chapterCardScale of [0.5, 1, 2])
              for (const watermark of [false, true])
                for (const colorLegend of [false, true])
                  for (const photo of [false, true])
                    for (const finale of [false, true])
                      for (const mapCredits of [SHORT_MAP_CREDITS, LONG_MAP_CREDITS]) {
                        const base: OverlayScenario = {
                          width,
                          height,
                          firstPanel,
                          secondPanel,
                          chart:
                            chartScale !== null && (firstPanel === "top" || firstPanel === "bottom")
                              ? { panel: "first", side: "right", scale: chartScale }
                              : null,
                          chapterCard: true,
                          watermark,
                          chapterCardScale,
                          photo,
                          finale,
                          colorLegend,
                        };
                        const old = solveScenario(base);
                        const credit = estimateMapCreditRect(mapCredits, width, height);
                        const touched = drawnRects(old).some(([, rect]) => rectsIntersect(rect, credit, 12));
                        if (touched) continue;
                        compared++;
                        const next = solveScenario({ ...base, mapCredits });
                        if (JSON.stringify({ ...next, mapCreditRect: null }) !== JSON.stringify(old)) {
                          changed.push(`${preset}|${firstPanel}|${secondPanel ?? "-"}|chart ${chartScale}|c${chapterCardScale}`);
                        }
                      }
    }
    expect(compared).toBeGreaterThan(1_000);
    expect({ count: changed.length, first: changed.slice(0, 10) }).toEqual({ count: 0, first: [] });
  });
});

describe("climb callouts and the map credit", () => {
  const callouts: OverlayScenario = {
    width: 1080,
    height: 1920,
    firstPanel: "top",
    secondPanel: null,
      chapterCard: false,
    watermark: false,
  };

  it("keeps every climb callout clear of the credit for summits in the bottom-right corner", () => {
    let placed = 0;
    for (const mapCredits of [SHORT_MAP_CREDITS, LONG_MAP_CREDITS]) {
      for (let screenX = 620; screenX <= 1080; screenX += 40) {
        for (let screenY = 1880; screenY <= 1940; screenY += 10) {
          const layout = solveScenario({
            ...callouts,
            mapCredits,
            climbCalloutTargets: [{ id: "summit", screenX, screenY, summitName: "Col du Test", elevLabel: "2,115 m" }],
          });
          for (const callout of layout.climbCallouts) {
            placed++;
            expect(rectsIntersect(callout.rect, layout.mapCreditRect!), `${screenX},${screenY}`).toBe(false);
          }
        }
      }
    }
    expect(placed).toBeGreaterThan(0);
  });

  it("lists placed climb callouts among the drawn rects", () => {
    const layout = solveScenario({
      ...callouts,
      mapCredits: SHORT_MAP_CREDITS,
      climbCalloutTargets: [{ id: "summit", screenX: 540, screenY: 900, summitName: "Col du Test", elevLabel: "2,115 m" }],
    });
    expect(layout.climbCallouts).toHaveLength(1);
    expect(drawnRects(layout).map(([name]) => name)).toContain("climbCallout0");
  });
});
