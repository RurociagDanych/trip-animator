import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { RESOLUTION_PRESETS, type PanelPosition } from "../lib/api/types";
import {
  estimateChapterCardSize,
  estimateElevationOverlaySize,
  estimateFinalePosterSize,
  hudFrameScaleFactor,
  MIN_CHAPTER_CARD_SCALE,
  rectsIntersect,
  type Rect,
} from "../lib/geo/layout";
import {
  frameOf,
  insideFrame,
  overlappingPairs,
  solveScenario,
  type OverlayScenario,
} from "./overlay-layout-scenarios";

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];
const SCALES = [0.5, 1, 2];

describe("overlay scale in the layout solver", () => {
  it("draws the elevation chart at scale times the frame factor", () => {
    const landscape = solveScenario({
      width: 1920,
      height: 1080,
      firstPanel: "top",
      secondPanel: null,
      elevation: true,
      chapterCard: false,
      watermark: false,
      elevationScale: 2,
    });
    expect(landscape.elevation?.rect).toMatchObject({ width: 472, height: 168 });
    expect(landscape.elevation?.scale).toBe(2);

    const portrait = solveScenario({
      width: 1080,
      height: 1920,
      firstPanel: "top",
      secondPanel: null,
      elevation: true,
      chapterCard: false,
      watermark: false,
    });
    expect(hudFrameScaleFactor(1080, 1920)).toBe(1.6);
    expect(portrait.elevation?.rect).toMatchObject({ width: 378, height: 134 });
    expect(portrait.elevation?.scale).toBeCloseTo(1.6, 5);
  });

  it("rounds the effective scale to two decimals instead of truncating it", () => {
    const portrait = solveScenario({
      width: 1080,
      height: 1920,
      firstPanel: "top",
      secondPanel: null,
      elevation: true,
      chapterCard: false,
      watermark: false,
      elevationScale: 0.7,
    });
    expect(portrait.elevation?.scale).toBe(1.12);
    expect(portrait.elevation?.rect.width).toBe(Math.round(236 * 1.12));
  });

  it("draws the chapter card at scale times the frame factor", () => {
    const base = estimateChapterCardSize(1920);
    const landscape = solveScenario({
      width: 1920,
      height: 1080,
      firstPanel: "top",
      secondPanel: null,
      elevation: false,
      chapterCard: true,
      watermark: false,
      chapterCardScale: 1.5,
    });
    expect(landscape.chapterCard?.rect).toMatchObject({
      width: Math.round(base.width * 1.5),
      height: Math.round(base.height * 1.5),
    });
    expect(landscape.chapterCard?.scale).toBe(1.5);
  });

  it("shrinks an overlay that cannot fit at the requested scale", () => {
    const layout = solveScenario({
      width: 720,
      height: 720,
      firstPanel: "bottom",
      secondPanel: "top",
      elevation: true,
      chapterCard: true,
      watermark: true,
      elevationScale: 2,
      chapterCardScale: 2,
    });
    expect(layout.elevation!.scale).toBeLessThan(2 * 1.6);
    expect(layout.chapterCard!.scale).toBeLessThan(2 * 1.6);
    expect(estimateElevationOverlaySize().width * layout.elevation!.scale).toBeLessThanOrEqual(720);
  });

    it("keeps all overlay kinds inside the frame and apart at every export resolution and scale", () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...RESOLUTION_PRESETS),
        fc.constantFrom(...POSITIONS),
        fc.constantFrom(...POSITIONS),
        fc.constantFrom(...SCALES),
        fc.constantFrom(...SCALES),
        (preset, firstPanel, secondPanel, elevationScale, chapterCardScale) => {
          const { width, height } = frameOf(preset);
          const scenario: OverlayScenario = {
            width,
            height,
            firstPanel,
            secondPanel,
            elevation: true,
            chapterCard: true,
            watermark: true,
            elevationScale,
            chapterCardScale,
          };
          const layout = solveScenario(scenario);
          const rects: [string, Rect][] = [
            ["panel0", layout.huds[0]!.rect],
            ["panel1", layout.huds[1]!.rect],
            ["elevation", layout.elevation!.rect],
            ["chapterCard", layout.chapterCard!.rect],
            ["watermark", layout.watermarkRect!],
          ];
          for (const [name, rect] of rects) {
            expect(insideFrame(rect, width, height), `${name} inside ${preset}`).toBe(true);
          }
          for (let i = 0; i < rects.length; i++) {
            for (let j = i + 1; j < rects.length; j++) {
              const [nameA, a] = rects[i]!;
              const [nameB, b] = rects[j]!;
              expect(rectsIntersect(a, b), `${nameA} vs ${nameB} in ${preset}`).toBe(false);
            }
          }
        },
      ),
      { numRuns: 600 },
    );
  });
});

describe("finale poster placement", () => {
  it("keeps the finale poster off the elevation chart on a portrait frame", () => {
    const layout = solveScenario({
      width: 720,
      height: 900,
      firstPanel: "bottom",
      secondPanel: null,
      elevation: true,
      chapterCard: true,
      watermark: false,
      finale: true,
    });
    expect(layout.finalePoster?.rect).toMatchObject(estimateFinalePosterSize(720, 900));
    expect(overlappingPairs(layout)).toEqual([]);
  });

  it("keeps the finale poster off the chapter card on a square frame", () => {
    const layout = solveScenario({
      width: 720,
      height: 720,
      firstPanel: "top",
      secondPanel: "bottom",
      elevation: false,
      chapterCard: true,
      watermark: true,
      photo: true,
      finale: true,
    });
    expect(layout.finalePoster?.rect).toMatchObject(estimateFinalePosterSize(720, 720));
    expect(overlappingPairs(layout)).toEqual([]);
  });

  it("hides the elevation chart while a finale poster has no free placement", () => {
    const scenario: OverlayScenario = {
      width: 720,
      height: 720,
      firstPanel: "left",
      secondPanel: "right",
      elevation: true,
      chapterCard: false,
      watermark: false,
    };
    expect(solveScenario(scenario).elevation).not.toBeNull();
    const layout = solveScenario({ ...scenario, finale: true });
    expect(layout.finalePoster?.rect).toMatchObject(estimateFinalePosterSize(720, 720));
    expect(layout.elevation).toBeNull();
  });
});

describe("chapter card fitting", () => {
  it.each([
    ["720x1280 top panel, chart 1.7, card 0.5", 720, 1280, "top", 1.7],
    ["720x720 top panel, chart 2.0, card 0.5", 720, 720, "top", 2],
  ] as const)("never draws the card below 0.6 or over the chart: %s", (_name, width, height, firstPanel, elevationScale) => {
    const layout = solveScenario({
      width,
      height,
      firstPanel,
      secondPanel: null,
      elevation: true,
      chapterCard: true,
      watermark: false,
      photo: true,
      elevationScale,
      chapterCardScale: 0.5,
    });
    if (layout.chapterCard) {
      expect(layout.chapterCard.scale).toBeGreaterThanOrEqual(MIN_CHAPTER_CARD_SCALE);
    }
    expect(overlappingPairs(layout)).toEqual([]);
  });

  it.each([
    ["720x900 top and bottom panels, default scales", 720, 900, "bottom", 1, 1, false],
    ["1080x1080 top panel, color legend, chart 0.5, card 2.0", 1080, 1080, null, 0.5, 2, true],
  ] as const)(
    "keeps the chapter card size when a photo card appears: %s",
    (_name, width, height, secondPanel, elevationScale, chapterCardScale, colorLegend) => {
      const scenario: OverlayScenario = {
        width,
        height,
        firstPanel: "top",
        secondPanel,
        elevation: true,
        chapterCard: true,
        watermark: false,
        elevationScale,
        chapterCardScale,
        colorLegend,
      };
      const withoutPhoto = solveScenario(scenario);
      const withPhoto = solveScenario({ ...scenario, photo: true });
      expect(withPhoto.photoCard).not.toBeNull();
      expect(withoutPhoto.chapterCard).not.toBeNull();
      expect(withPhoto.chapterCard?.scale ?? withoutPhoto.chapterCard?.scale).toBe(withoutPhoto.chapterCard?.scale);
    },
  );
});

describe("elevation chart and photo card", () => {
  it.each([
    ["720x720 top and bottom panels, chart 1.8, color legend", "top", "bottom", 1.8, false],
    ["720x720 bottom and left panels, chart 1.5, color legend, watermark", "bottom", "left", 1.5, true],
  ] as const)(
    "keeps the photo card off panels and the legend when the chart takes its corner: %s",
    (_name, firstPanel, secondPanel, elevationScale, watermark) => {
      const layout = solveScenario({
        width: 720,
        height: 720,
        firstPanel,
        secondPanel,
        elevation: true,
        chapterCard: false,
        watermark,
        photo: true,
        colorLegend: true,
        elevationScale,
      });
      expect(layout.photoCard).not.toBeNull();
      expect(overlappingPairs(layout)).toEqual([]);
    },
  );

  it("keeps a scaled-up elevation chart off the photo card", () => {
    const layout = solveScenario({
      width: 720,
      height: 720,
      firstPanel: "top",
      secondPanel: "left",
      elevation: true,
      chapterCard: false,
      watermark: false,
      photo: true,
      elevationScale: 2,
    });
    expect(layout.photoCard).not.toBeNull();
    expect(overlappingPairs(layout)).toEqual([]);
  });
});
