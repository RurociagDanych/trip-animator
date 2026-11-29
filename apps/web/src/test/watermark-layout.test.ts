import fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  createDefaultRenderSpecV2,
  type PanelPosition,
  type StatisticMetric,
} from "../lib/api/types";
import { rectsIntersect, solveStageLayout, type Rect } from "../lib/geo/layout";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";

const METRICS: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "distance-remaining",
  "speed",
  "elevation",
  "elapsed-time",
  "grade",
  "hr",
];

const SIZES: [number, number][] = [
  [1920, 1080],
  [1280, 720],
  [1080, 1920],
  [720, 1280],
  [1080, 1080],
  [720, 720],
  [1080, 1350],
  [720, 900],
];

const POSITIONS: PanelPosition[] = ["top", "bottom", "left", "right"];
const WATERMARK = { width: 192, height: 28 };
const RIGHT_MARGIN = 12;
const BOTTOM_MARGIN = 28;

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

const STAGE: TimelineStage = {
  id: "stage-watermark",
  name: "Watermark Stage",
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

function solve(
  w: number,
  h: number,
  position: PanelPosition,
  metricCount: number,
  options: { isPreview?: boolean; elevation?: boolean; photo?: boolean; editorChipRect?: Rect | null } = {},
) {
  const spec = createDefaultRenderSpecV2();
  spec.camera_mode = "fit-track";
  spec.elevation_chart_overlay = options.elevation ?? false;
  spec.statistics_panels[0]!.position = position;
  spec.statistics_panels[0]!.metrics = METRICS.slice(0, metricCount);
  const evaluated = evaluateTimeline([STAGE], spec, 0.5);
  return solveStageLayout({
    stages: [STAGE],
    spec,
    evaluated,
    viewportW: w,
    viewportH: h,
    isPreview: options.isPreview ?? true,
    hasActivePhoto: options.photo ?? false,
    editorChipRect: options.editorChipRect,
  });
}

function drawnWatermarkRect(w: number, h: number): Rect {
  return {
    x: w - RIGHT_MARGIN - WATERMARK.width,
    y: h - BOTTOM_MARGIN - WATERMARK.height,
    width: WATERMARK.width,
    height: WATERMARK.height,
  };
}

describe("preview watermark placement", () => {
  it("keeps the watermark out of every panel at every frame size, position and metric count", () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...SIZES),
        fc.constantFrom(...POSITIONS),
        fc.integer({ min: 1, max: 8 }),
        fc.boolean(),
        ([w, h], position, count, elevation) => {
          const layout = solve(w, h, position, count, { elevation });
          const hud = layout.huds[0]!;
          expect(layout.watermarkRect).not.toBeNull();
          expect(rectsIntersect(layout.watermarkRect!, hud.rect)).toBe(false);
        },
      ),
      { numRuns: 400 },
    );
  });

  it("places the watermark right-aligned just above a bottom panel that covers its default box", () => {
    const layout = solve(1080, 1920, "bottom", 5);
    const hud = layout.huds[0]!;
    expect(rectsIntersect(drawnWatermarkRect(1080, 1920), hud.rect)).toBe(true);
    expect(layout.watermarkRect).toEqual({
      x: 1080 - RIGHT_MARGIN - WATERMARK.width,
      y: hud.rect.y - 12 - WATERMARK.height,
      width: WATERMARK.width,
      height: WATERMARK.height,
    });
  });

  it("keeps the drawn default box wherever no panel covers it", () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...SIZES),
        fc.constantFrom(...POSITIONS),
        fc.integer({ min: 1, max: 8 }),
        ([w, h], position, count) => {
          const layout = solve(w, h, position, count);
          const drawn = drawnWatermarkRect(w, h);
          const hud = layout.huds[0]!;
          if (!rectsIntersect(drawn, hud.rect)) {
            expect(layout.watermarkRect).toEqual(drawn);
          }
        },
      ),
      { numRuns: 400 },
    );
  });

  it("does not move panels for the watermark", () => {
    for (const [w, h] of SIZES) {
      for (const position of POSITIONS) {
        const preview = solve(w, h, position, 5, { isPreview: true });
        const exported = solve(w, h, position, 5, { isPreview: false });
        expect(preview.huds[0]!.rect).toEqual(exported.huds[0]!.rect);
      }
    }
  });

  it("returns no watermark box outside preview", () => {
    expect(solve(1080, 1920, "bottom", 5, { isPreview: false }).watermarkRect).toBeNull();
  });
});

describe("editor resolution chip reservation", () => {
  const chip = (w: number, h: number): Rect => ({ x: w - 12 - 146, y: h - 28 - 24, width: 146, height: 24 });

  it("keeps the elevation overlay, photo card and legend off the reserved chip box", () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...SIZES),
        fc.constantFrom(...POSITIONS),
        fc.integer({ min: 1, max: 8 }),
        ([w, h], position, count) => {
          const editorChipRect = chip(w, h);
          const layout = solve(w, h, position, count, {
            isPreview: false,
            elevation: true,
            photo: true,
            editorChipRect,
          });
          for (const box of [layout.elevation?.rect, layout.photoCard?.rect, layout.colorLegend?.rect]) {
            if (box) expect(rectsIntersect(box, editorChipRect)).toBe(false);
          }
        },
      ),
      { numRuns: 300 },
    );
  });

  it("changes nothing when no chip is reserved", () => {
    const without = solve(1080, 1920, "bottom", 5, { isPreview: false, elevation: true, photo: true });
    const withNull = solve(1080, 1920, "bottom", 5, {
      isPreview: false,
      elevation: true,
      photo: true,
      editorChipRect: null,
    });
    expect(withNull).toEqual(without);
  });
});
