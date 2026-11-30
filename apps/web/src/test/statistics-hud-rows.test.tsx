import { render } from "@testing-library/react";
import fc from "fast-check";
import { describe, expect, it } from "vitest";
import { StatisticsHud } from "../components/stage/StatisticsHud";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type StatisticMetric,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { estimateStatisticsHudSize, solveStageLayout } from "../lib/geo/layout";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";

const EIGHT: StatisticMetric[] = [
  "trip-day",
  "distance-travelled",
  "distance-remaining",
  "speed",
  "elevation",
  "elapsed-time",
  "grade",
  "hr",
];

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
  id: "stage-hud-rows",
  name: "Rows Stage",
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

function panel(metrics: StatisticMetric[], patch: Partial<StatisticsPanelConfig> = {}): StatisticsPanelConfig {
  return { ...createDefaultStatisticsPanelConfig(), metrics, ...patch };
}

function solveFor(config: StatisticsPanelConfig, viewportW: number, viewportH: number) {
  const spec = createDefaultRenderSpecV2();
  spec.statistics_panels = [config];
  const evaluated = evaluateTimeline([STAGE], spec, 0.5);
  const solution = solveStageLayout({
    stages: [STAGE],
    spec,
    evaluated,
    viewportW,
    viewportH,
    isPreview: false,
    hasActivePhoto: false,
  });
  return { evaluated, hud: solution.huds[0]!, fitPadding: solution.fitPadding };
}

function renderPlaced(config: StatisticsPanelConfig, viewportW: number, viewportH: number) {
  const { evaluated, hud } = solveFor(config, viewportW, viewportH);
  const view = render(
    <StatisticsHud config={config} units="metric" state={evaluated} layoutPlacement={hud} />,
  );
  return { view, hud };
}

function metricsPerRow(container: HTMLElement): string[][] {
  return [...container.querySelectorAll("[data-hud-row]")].map((row) =>
    [...row.querySelectorAll("[data-metric]")].map((el) => el.getAttribute("data-metric")!),
  );
}

const PARITY: Record<
  string,
  { rect: { x: number; y: number; width: number; height: number }; slot: string; scale: number; fitPadding: unknown }
> = {
  "1920x1080-5-top-render": {"rect": {"x": 640, "y": 12, "width": 640, "height": 64}, "slot": "top-center", "scale": 1, "fitPadding": {"top": 96, "bottom": 48, "left": 48, "right": 48}},
  "1920x1080-5-bottom-render": {"rect": {"x": 640, "y": 1004, "width": 640, "height": 64}, "slot": "bottom-center", "scale": 1, "fitPadding": {"top": 48, "bottom": 96, "left": 48, "right": 48}},
  "1920x1080-8-top-render": {"rect": {"x": 484, "y": 12, "width": 952, "height": 64}, "slot": "top-center", "scale": 1, "fitPadding": {"top": 96, "bottom": 48, "left": 48, "right": 48}},
  "1920x1080-8-bottom-render": {"rect": {"x": 484, "y": 1004, "width": 952, "height": 64}, "slot": "bottom-center", "scale": 1, "fitPadding": {"top": 48, "bottom": 96, "left": 48, "right": 48}},
  "1280x720-5-top-render": {"rect": {"x": 320, "y": 12, "width": 640, "height": 64}, "slot": "top-center", "scale": 1, "fitPadding": {"top": 96, "bottom": 48, "left": 48, "right": 48}},
  "1280x720-5-bottom-render": {"rect": {"x": 320, "y": 644, "width": 640, "height": 64}, "slot": "bottom-center", "scale": 1, "fitPadding": {"top": 48, "bottom": 96, "left": 48, "right": 48}},
  "1280x720-8-top-render": {"rect": {"x": 164, "y": 12, "width": 952, "height": 64}, "slot": "top-center", "scale": 1, "fitPadding": {"top": 96, "bottom": 48, "left": 48, "right": 48}},
  "1280x720-8-bottom-render": {"rect": {"x": 164, "y": 644, "width": 952, "height": 64}, "slot": "bottom-center", "scale": 1, "fitPadding": {"top": 48, "bottom": 96, "left": 48, "right": 48}},
};

describe("landscape parity with the single-row solver", () => {
  for (const [key, expected] of Object.entries(PARITY)) {
    it(`keeps ${key} identical to the previous solver output`, () => {
      const [size, count, position] = key.split("-") as [string, string, PanelPosition];
      const [w, h] = size.split("x").map(Number) as [number, number];
      const config = panel(count === "8" ? EIGHT : createDefaultStatisticsPanelConfig().metrics, { position });
      const { hud, fitPadding } = solveFor(config, w, h);
      expect({ rect: hud.rect, slot: hud.slot, scale: hud.scale, fitPadding }).toEqual(expected);
    });
  }
});

const LARGE_TEXT_LANDSCAPE: Record<
  string,
  { rect: { x: number; y: number; width: number; height: number }; scale: number }
> = {
  "1280x720-5-top-48-1": { rect: { x: 122, y: 12, width: 1036, height: 100 }, scale: 1 },
  "1280x720-5-top-48-1.5": { rect: { x: 138, y: 12, width: 1004, height: 276 }, scale: 1.5 },
  "1280x720-5-top-72-1.5": { rect: { x: 14, y: 12, width: 1252, height: 348 }, scale: 1.36 },
  "1280x720-8-top-48-1": { rect: { x: 214, y: 12, width: 852, height: 184 }, scale: 1 },
  "1280x720-8-top-48-1.5": { rect: { x: 12, y: 12, width: 1256, height: 272 }, scale: 1.47 },
  "1280x720-8-top-72-1.5": { rect: { x: 12, y: 12, width: 1256, height: 272 }, scale: 1.06 },
  "1280x720-5-bottom-48-1": { rect: { x: 122, y: 608, width: 1036, height: 100 }, scale: 1 },
  "1280x720-5-bottom-48-1.5": { rect: { x: 138, y: 432, width: 1004, height: 276 }, scale: 1.5 },
  "1280x720-5-bottom-72-1.5": { rect: { x: 14, y: 360, width: 1252, height: 348 }, scale: 1.36 },
  "1280x720-8-bottom-48-1": { rect: { x: 214, y: 524, width: 852, height: 184 }, scale: 1 },
  "1280x720-8-bottom-48-1.5": { rect: { x: 12, y: 436, width: 1256, height: 272 }, scale: 1.47 },
  "1280x720-8-bottom-72-1.5": { rect: { x: 12, y: 436, width: 1256, height: 272 }, scale: 1.06 },
  "1920x1080-5-top-48-1": { rect: { x: 442, y: 12, width: 1036, height: 100 }, scale: 1 },
  "1920x1080-5-top-48-1.5": { rect: { x: 182, y: 12, width: 1556, height: 152 }, scale: 1.5 },
  "1920x1080-5-top-72-1.5": { rect: { x: 270, y: 12, width: 1380, height: 384 }, scale: 1.5 },
  "1920x1080-8-top-48-1": { rect: { x: 168, y: 12, width: 1584, height: 100 }, scale: 1 },
  "1920x1080-8-top-48-1.5": { rect: { x: 320, y: 12, width: 1280, height: 276 }, scale: 1.5 },
  "1920x1080-8-top-72-1.5": { rect: { x: 72, y: 12, width: 1776, height: 384 }, scale: 1.5 },
  "1920x1080-5-bottom-48-1": { rect: { x: 442, y: 968, width: 1036, height: 100 }, scale: 1 },
  "1920x1080-5-bottom-48-1.5": { rect: { x: 182, y: 916, width: 1556, height: 152 }, scale: 1.5 },
  "1920x1080-5-bottom-72-1.5": { rect: { x: 270, y: 684, width: 1380, height: 384 }, scale: 1.5 },
  "1920x1080-8-bottom-48-1": { rect: { x: 168, y: 968, width: 1584, height: 100 }, scale: 1 },
  "1920x1080-8-bottom-48-1.5": { rect: { x: 320, y: 792, width: 1280, height: 276 }, scale: 1.5 },
  "1920x1080-8-bottom-72-1.5": { rect: { x: 72, y: 684, width: 1776, height: 384 }, scale: 1.5 },
};

describe("landscape panels at large text size and scale", () => {
  for (const [key, expected] of Object.entries(LARGE_TEXT_LANDSCAPE)) {
    it(`pins ${key} to the two-row layout`, () => {
      const [size, count, position, textSize, scale] = key.split("-") as [string, string, PanelPosition, string, string];
      const [w, h] = size.split("x").map(Number) as [number, number];
      const config = panel(count === "8" ? EIGHT : createDefaultStatisticsPanelConfig().metrics, {
        position,
        text_size: Number(textSize),
        scale: Number(scale),
      });
      const { hud } = solveFor(config, w, h);
      expect({ rect: hud.rect, scale: hud.scale }).toEqual(expected);
    });
  }
});

describe("two-row horizontal statistics panel", () => {
  it("reports one row when the metrics fit in one row", () => {
    const size = estimateStatisticsHudSize(panel(EIGHT), true, 1920, 1080);
    expect(size.rows).toBe(1);
    expect(size.scale).toBe(1);
  });

  it("uses two rows at the configured scale before shrinking in a 720 wide frame", () => {
    const size = estimateStatisticsHudSize(panel(EIGHT), true, 720, 405);
    expect(size.rows).toBe(2);
    expect(size.scale).toBe(1);
    expect(size.width).toBe(536);
    expect(size.height).toBe(112);
  });

  it("keeps the default five metrics in one row at 720 wide and splits them in two at 600 wide", () => {
    expect(estimateStatisticsHudSize(panel(createDefaultStatisticsPanelConfig().metrics), true, 720, 405).rows).toBe(1);
    const narrow = estimateStatisticsHudSize(panel(createDefaultStatisticsPanelConfig().metrics), true, 600, 338);
    expect(narrow.rows).toBe(2);
    expect(narrow.scale).toBe(1);
  });

  it("shrinks only when two rows still do not fit", () => {
    const eight = estimateStatisticsHudSize(panel(EIGHT), true, 303, 540);
    expect(eight.rows).toBe(2);
    expect(eight.scale).toBe(0.52);
    const five = estimateStatisticsHudSize(panel(createDefaultStatisticsPanelConfig().metrics), true, 303, 540);
    expect(five.rows).toBe(2);
    expect(five.scale).toBe(0.64);
  });

  it("never reports more than two rows and keeps a single metric in one row", () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 240, max: 1920 }),
        fc.integer({ min: 1, max: 8 }),
        fc.boolean(),
        fc.constantFrom<PanelPosition>("top", "bottom"),
        (viewportW, count, chip, position) => {
          const size = estimateStatisticsHudSize(panel(EIGHT.slice(0, count), { position }), chip, viewportW, 1080);
          expect(size.rows).toBeLessThanOrEqual(2);
          if (count === 1) expect(size.rows).toBe(1);
        },
      ),
      { numRuns: 200 },
    );
  });

  it("leaves side panels in a single column", () => {
    const left = estimateStatisticsHudSize(panel(EIGHT, { position: "left" }), true, 1080, 1920);
    expect(left).toEqual({ width: 212, height: 700, scale: 1.6, rows: 1 });
    const right = estimateStatisticsHudSize(panel(EIGHT, { position: "right" }), true, 303, 540);
    expect(right).toEqual({ width: 156, height: 516, scale: 1.18, rows: 1 });
  });

  it("renders the even split with the first row taking the extra metric", () => {
    const eight = renderPlaced(panel(EIGHT), 720, 405);
    expect(metricsPerRow(eight.view.container)).toEqual([EIGHT.slice(0, 4), EIGHT.slice(4)]);
    eight.view.unmount();

    const five = renderPlaced(panel(createDefaultStatisticsPanelConfig().metrics), 600, 338);
    const all = createDefaultStatisticsPanelConfig().metrics;
    expect(metricsPerRow(five.view.container)).toEqual([all.slice(0, 3), all.slice(3)]);
  });

  it("renders one row when the estimator reports one row", () => {
    const { view, hud } = renderPlaced(panel(EIGHT), 1920, 1080);
    expect(hud.rows).toBe(1);
    expect(metricsPerRow(view.container)).toEqual([EIGHT]);
  });

  it("keeps the activity chip in the first row", () => {
    const { view } = renderPlaced(panel(EIGHT), 720, 405);
    const rows = view.container.querySelectorAll("[data-hud-row]");
    expect(rows[0]!.querySelector("[data-testid='hud-activity-chip']")).not.toBeNull();
    expect(rows[1]!.querySelector("[data-testid='hud-activity-chip']")).toBeNull();
  });

  it("renders exactly the row count the estimator reports", () => {
    fc.assert(
      fc.property(
        fc.constantFrom<[number, number]>([1920, 1080], [1080, 1920], [1080, 1080], [720, 1280], [303, 540], [540, 540], [960, 540]),
        fc.integer({ min: 1, max: 8 }),
        fc.constantFrom<PanelPosition>("top", "bottom"),
        ([w, h], count, position) => {
          const config = panel(EIGHT.slice(0, count), { position });
          const { view, hud } = renderPlaced(config, w, h);
          const rendered = metricsPerRow(view.container);
          expect(rendered.length).toBe(hud.rows);
          view.unmount();
        },
      ),
      { numRuns: 80 },
    );
  });
});
