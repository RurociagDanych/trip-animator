import { describe, expect, it } from "vitest";
import {
  estimateChapterCardSize,
  estimateFinalePosterSize,
  hudFrameScaleFactor,
  MIN_CHAPTER_CARD_SCALE,
} from "../lib/geo/layout";
import {
  overlappingPairs,
  solveScenario,
  type OverlayScenario,
} from "./overlay-layout-scenarios";

describe("overlay scale in the layout solver", () => {
  it("sizes the panel rect from the chart size, the panel scale and the frame factor", () => {
    const landscape = solveScenario({
      width: 1920,
      height: 1080,
      firstPanel: "top",
      secondPanel: null,
      chart: { panel: "first", side: "right", scale: 2 },
      chapterCard: false,
      watermark: false,
    });
    expect(landscape.huds[0]).toMatchObject({ scale: 1, rows: 1 });
    expect(landscape.huds[0]?.rect.height).toBe(172);

    const portrait = solveScenario({
      width: 1080,
      height: 1920,
      firstPanel: "top",
      secondPanel: null,
      chart: { panel: "first", side: "right", scale: 1 },
      chapterCard: false,
      watermark: false,
    });
    expect(hudFrameScaleFactor(1080, 1920)).toBe(1.6);
    expect(portrait.huds[0]?.scale).toBeLessThanOrEqual(1.6);
    expect(portrait.huds[0]?.rect.height).toBeGreaterThanOrEqual(Math.ceil((84 + 2) * portrait.huds[0]!.scale));
  });

  it("draws the chapter card at scale times the frame factor", () => {
    const base = estimateChapterCardSize(1920);
    const landscape = solveScenario({
      width: 1920,
      height: 1080,
      firstPanel: "top",
      secondPanel: null,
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

  it("shrinks a panel with the chart, chart included, when it cannot fit at the requested scale", () => {
    const layout = solveScenario({
      width: 720,
      height: 720,
      firstPanel: "bottom",
      secondPanel: "top",
      chart: { panel: "first", side: "right", scale: 2 },
      chapterCard: true,
      watermark: true,
      chapterCardScale: 2,
    });
    const panel = layout.huds[0]!;
    expect(panel.scale).toBeLessThan(1.6);
    expect(panel.rect.width).toBeLessThanOrEqual(720 - 24);
    expect(overlappingPairs(layout)).toEqual([]);
  });
});

describe("finale poster placement", () => {
  it("keeps the finale poster off the elevation chart on a portrait frame", () => {
    const layout = solveScenario({
      width: 720,
      height: 900,
      firstPanel: "bottom",
      secondPanel: null,
      chart: { panel: "first", side: "right", scale: 1 },
      chapterCard: true,
      watermark: false,
      finale: true,
    });
    expect(layout.finalePoster?.rect).toMatchObject(estimateFinalePosterSize(720, 900));
    expect(layout.huds[0]).not.toBeNull();
    expect(layout.chapterCard).not.toBeNull();
    expect(overlappingPairs(layout)).toEqual([]);
  });

  // The poster has priority over the card: with the watermark the bottom card has no free place
  // beside the poster, so it is not drawn instead of overlapping.
  it.each([
    [false, "top", true],
    [false, "bottom", true],
    [true, "top", true],
    [true, "bottom", false],
  ] as const)(
    "square frame with top and bottom panels, watermark %s, %s card: card kept %s, poster full size and clear",
    (watermark, chapterCardPosition, cardKept) => {
      const layout = solveScenario({
        width: 720,
        height: 720,
        firstPanel: "top",
        secondPanel: "bottom",
        chapterCard: true,
        chapterCardPosition,
        watermark,
        photo: true,
        finale: true,
      });
      expect(layout.finalePoster?.rect).toMatchObject(estimateFinalePosterSize(720, 720));
      expect(layout.chapterCard !== null).toBe(cardKept);
      expect(layout.photoCard).not.toBeNull();
      expect(overlappingPairs(layout)).toEqual([]);
    },
  );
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
      chart: { panel: "first", side: "right", scale: elevationScale },
      chapterCard: true,
      watermark: false,
      photo: true,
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
        chart: { panel: "first", side: "right", scale: elevationScale },
        chapterCard: true,
        watermark: false,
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
        chart: { panel: "first", side: "right", scale: elevationScale },
        chapterCard: false,
        watermark,
        photo: true,
        colorLegend: true,
      });
      expect(layout.photoCard).not.toBeNull();
      expect(overlappingPairs(layout)).toEqual([]);
    },
  );

  it("keeps the photo card off a panel with a scaled-up elevation chart", () => {
    const layout = solveScenario({
      width: 720,
      height: 720,
      firstPanel: "top",
      secondPanel: "left",
      chart: { panel: "first", side: "right", scale: 2 },
      chapterCard: false,
      watermark: false,
      photo: true,
    });
    expect(layout.photoCard).not.toBeNull();
    expect(layout.huds[0]).not.toBeNull();
    expect(overlappingPairs(layout)).toEqual([]);
  });
});
