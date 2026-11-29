import fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type RenderSpecV2,
} from "../lib/api/types";
import {
  projectLngLatToScreen,
  estimateStatisticsHudSize,
  rectsIntersect,
  solveStageLayout,
} from "../lib/geo/layout";
import {
  evaluateTimeline,
  type TimelinePoint,
  type TimelineStage,
} from "../lib/geo/timeline";

function makePoint(lon: number, lat: number, cumDistM: number, elapsedS: number): TimelinePoint {
  return {
    lat,
    lon,
    lonUnwrapped: lon,
    elevM: 1200,
    cumDistM,
    globalDistM: cumDistM,
    speedMps: 6,
    gradePct: 1,
    elapsedS,
    globalElapsedS: elapsedS,
    tsUtcMs: 1_750_000_000_000 + elapsedS * 1000,
    segmentIdx: 0,
  };
}

function makeLinearStage(points: TimelinePoint[]): TimelineStage {
  const last = points[points.length - 1]!;
  return {
    id: "stage-layout",
    name: "Layout Stage",
    dayIndex: 1,
    stageOrder: 0,
    activityType: "cycling",
    color: "#38bdf8",
    transition: "none",
    distanceM: last.cumDistM,
    elevationGainM: 200,
    movingSeconds: last.elapsedS,
    elapsedSeconds: last.elapsedS,
    hasTimestamps: true,
    points,
  };
}

describe("Geo layout & collision solver (layout.ts)", () => {
  it("clamps fitPadding so left+right <= 0.55*W and top+bottom <= 0.55*H across all viewports", () => {
    // Route running directly North (333 km over 20s): distant trail crosses top edge,
    // but the active marker stays centered in the padded safe area.
    const stage = makeLinearStage([
      makePoint(0.4512, 0.2173, 0, 0),
      makePoint(0.7113, 0.3552, 15_000, 1500),
    ]);

    fc.assert(
      fc.property(
        fc.integer({ min: 280, max: 1920 }),
        fc.integer({ min: 280, max: 1920 }),
        fc.constantFrom<PanelPosition>("top", "bottom", "left", "right"),
        fc.double({ min: 0.5, max: 2.0, noNaN: true }),
        fc.boolean(),
        (viewportW, viewportH, position, scale, elevOverlay) => {
          const spec = createDefaultRenderSpecV2();
          spec.camera_mode = "fit-track";
          spec.elevation_chart_overlay = elevOverlay;
          spec.statistics_panels[0]!.position = position;
          spec.statistics_panels[0]!.scale = scale;

          const evaluated = evaluateTimeline([stage], spec, 0.5);
          const layout = solveStageLayout({
            stages: [stage],
            spec,
            evaluated,
            viewportW,
            viewportH,
            compact: true,
            isPreview: true,
            hasActivePhoto: true,
          });

          expect(layout.fitPadding.left + layout.fitPadding.right).toBeLessThanOrEqual(
            Math.floor(viewportW * 0.55),
          );
          expect(layout.fitPadding.top + layout.fitPadding.bottom).toBeLessThanOrEqual(
            Math.floor(viewportH * 0.55),
          );
          expect(layout.followPadding.left + layout.followPadding.right).toBeLessThanOrEqual(
            Math.floor(viewportW * 0.55),
          );
          expect(layout.followPadding.top + layout.followPadding.bottom).toBeLessThanOrEqual(
            Math.floor(viewportH * 0.55),
          );
        },
      ),
    );
  });

  it("avoids self-overlap between HUD, elevation overlay, photo card, and watermark across 1920x1080 and 1080x1920", () => {
    const stage = makeLinearStage([
      makePoint(0.4512, 0.2173, 0, 0),
      makePoint(0.7113, 0.3552, 15_000, 1500),
    ]);
    const viewports = [
      { w: 1920, h: 1080 },
      { w: 1080, h: 1920 },
    ];
    const positions: PanelPosition[] = ["top", "bottom", "left", "right"];

    for (const vp of viewports) {
      for (const pos of positions) {
        const spec = createDefaultRenderSpecV2();
        spec.camera_mode = "fit-track";
        spec.elevation_chart_overlay = true;
        spec.statistics_panels[0]!.enabled = true;
        spec.statistics_panels[0]!.position = pos;

        const evaluated = evaluateTimeline([stage], spec, 0.5);
        const layout = solveStageLayout({
          stages: [stage],
          spec,
          evaluated,
          viewportW: vp.w,
          viewportH: vp.h,
          compact: false,
          isPreview: true,
          hasActivePhoto: true,
        });

        const boxes = [
          layout.huds[0]?.rect,
          layout.elevation?.rect,
          layout.photoCard?.rect,
          layout.watermarkRect,
        ].filter((b): b is NonNullable<typeof b> => Boolean(b));

        for (let i = 0; i < boxes.length; i++) {
          for (let j = i + 1; j < boxes.length; j++) {
            const hudUnderWatermark = boxes[i] === layout.huds[0]?.rect && boxes[j] === layout.watermarkRect;
            if (hudUnderWatermark) continue;
            expect(rectsIntersect(boxes[i]!, boxes[j]!)).toBe(false);
          }
        }
      }
    }
  });

  it("projects lng/lat deterministically with bearing and pitch", () => {
    const center: [number, number] = [0.5897, 0.3128];
    const centerScr = projectLngLatToScreen(center, center, 12, 0, 0, 1920, 1080);
    expect(centerScr.visible).toBe(true);
    expect(centerScr.x).toBeCloseTo(960, 2);
    expect(centerScr.y).toBeCloseTo(540, 2);

    const eastPoint: [number, number] = [0.6493, 0.3128];
    const eastBearing90 = projectLngLatToScreen(eastPoint, center, 12, 45, 90, 1920, 1080);
    expect(eastBearing90.visible).toBe(true);
    expect(eastBearing90.y).toBeLessThan(540);
    expect(Math.abs(eastBearing90.x - 960)).toBeLessThan(2);
  });

  it("keeps HUD anchored at nominal slot during normal follow-marker playback and only repositions if the active marker itself collides", () => {
    const stage = makeLinearStage([
      makePoint(0.4, -1.5, 0, 0),
      makePoint(0.4, 0, 166_500, 16_650),
      makePoint(0.4, 1.5, 333_000, 33_300),
    ]);
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.statistics_panels[0]!.position = "top";
    spec.statistics_panels[0]!.collision_avoidance = true;

    const evaluated = evaluateTimeline([stage], spec, 0.5);
    const centeredFollowCamera = {
      center: evaluated.markerPosition,
      zoom: 9.5,
      pitch: 0,
      bearing: 0,
    };

    const centeredRun = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      followCamera: centeredFollowCamera,
      travelDurationS: 20,
    });
    expect(centeredRun.huds[0]?.slot).toBe("top-center");

    const collidingFollowCamera = {
      center: [evaluated.markerPosition[0], evaluated.markerPosition[1] - 0.34] as [number, number],
      zoom: 9.5,
      pitch: 0,
      bearing: 0,
    };

    const run1 = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      followCamera: collidingFollowCamera,
      travelDurationS: 20,
    });
    const run2 = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      followCamera: collidingFollowCamera,
      travelDurationS: 20,
    });

    expect(run1.huds).toEqual(run2.huds);
    expect(run1.huds[0]?.slot).not.toBe("top-center");

    const disabledSpec = {
      ...spec,
      statistics_panels: [{ ...spec.statistics_panels[0]!, collision_avoidance: false }],
    };
    const disabledRun = solveStageLayout({
      stages: [stage],
      spec: disabledSpec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      followCamera: collidingFollowCamera,
      travelDurationS: 20,
    });
    expect(disabledRun.huds[0]?.slot).toBe("top-center");
  });

  it("places polaroid/cinematic photo cards, chapter cards, finale poster, and climb callouts without collisions", () => {
    const stage = makeLinearStage([
      makePoint(0.4512, 0.2173, 0, 0),
      makePoint(0.7113, 0.3552, 15_000, 1500),
    ]);
    const viewports = [
      { w: 1920, h: 1080 },
      { w: 1080, h: 1920 },
    ];

    for (const vp of viewports) {
      for (const photoStyle of ["polaroid", "cinematic"] as const) {
        const spec = createDefaultRenderSpecV2();
        spec.camera_mode = "fit-track";
        spec.elevation_chart_overlay = true;
        spec.photo_card_style = photoStyle;
        spec.show_chapter_cards = true;
        spec.show_finale_poster = true;
        spec.show_climb_callouts = true;

        const evaluated = evaluateTimeline([stage], spec, 0.5);
        const layout = solveStageLayout({
          stages: [stage],
          spec,
          evaluated,
          viewportW: vp.w,
          viewportH: vp.h,
          compact: false,
          isPreview: true,
          hasActivePhoto: true,
          hasActiveChapterCard: true,
          hasActiveFinalePoster: true,
          climbCalloutTargets: [
            { id: "c1", screenX: vp.w * 0.45, screenY: vp.h * 0.4 },
            { id: "c2", screenX: vp.w * 0.47, screenY: vp.h * 0.42 },
          ],
        });

        expect(layout.photoCard?.style).toBe(photoStyle);
        expect(layout.chapterCard).not.toBeNull();
        expect(layout.finalePoster).not.toBeNull();

        const boxes = [
          layout.huds[0]?.rect,
          layout.elevation?.rect,
          layout.photoCard?.rect,
          layout.chapterCard?.rect,
          layout.finalePoster?.rect,
          layout.watermarkRect,
          ...layout.climbCallouts.map((c) => c.rect),
        ].filter((b): b is NonNullable<typeof b> => Boolean(b));

        for (let i = 0; i < boxes.length; i++) {
          for (let j = i + 1; j < boxes.length; j++) {
            expect(rectsIntersect(boxes[i]!, boxes[j]!)).toBe(false);
          }
        }
      }
    }
  });

  it("suppresses climbCalloutTargets when show_climb_callouts is false and filters off-screen summit anchors", () => {
    const stage = makeLinearStage([
      makePoint(0.4512, 0.2173, 0, 0),
      makePoint(0.7113, 0.3552, 15_000, 1500),
    ]);
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    const evaluated = evaluateTimeline([stage], spec, 0.5);

    const disabledSpec = { ...spec, show_climb_callouts: false };
    const disabledLayout = solveStageLayout({
      stages: [stage],
      spec: disabledSpec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      climbCalloutTargets: [{ id: "c-hidden", screenX: 600, screenY: 360 }],
    });
    expect(disabledLayout.climbCallouts).toEqual([]);

    const filteredLayout = solveStageLayout({
      stages: [stage],
      spec: { ...spec, show_climb_callouts: true },
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      compact: false,
      isPreview: false,
      hasActivePhoto: false,
      climbCalloutTargets: [
        { id: "c-off-left", screenX: -120, screenY: 360 },
        { id: "c-off-right", screenX: 1400, screenY: 360 },
        { id: "c-off-top", screenX: 640, screenY: -80 },
        { id: "c-off-bottom", screenX: 640, screenY: 820 },
        { id: "c-on-screen", screenX: 640, screenY: 360 },
      ],
    });
    expect(filteredLayout.climbCallouts.map((c) => c.id)).toEqual(["c-on-screen"]);
  });
});

describe("Layout solver with two statistics panels", () => {
  const stage = makeLinearStage([
    makePoint(0.4, -1.5, 0, 0),
    makePoint(0.4, 0, 166_500, 16_650),
    makePoint(0.4, 1.5, 333_000, 33_300),
  ]);

  function twoPanelSpec(first: PanelPosition, second: PanelPosition): RenderSpecV2 {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.statistics_panels = [
      { ...createDefaultStatisticsPanelConfig(), position: first },
      { ...createDefaultStatisticsPanelConfig(), position: second },
    ];
    return spec;
  }

  function solve(
    spec: RenderSpecV2,
    options: { viewportW?: number; viewportH?: number; hasActivePhoto?: boolean } = {},
  ) {
    const evaluated = evaluateTimeline([stage], spec, 0.5);
    return solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: options.viewportW ?? 1920,
      viewportH: options.viewportH ?? 1080,
      compact: false,
      isPreview: false,
      hasActivePhoto: options.hasActivePhoto ?? false,
    });
  }

  it("exposes one placement per panel in spec order", () => {
    const layout = solve(twoPanelSpec("top", "bottom"));
    expect(layout.huds).toHaveLength(2);
    expect(layout.huds[0]?.slot).toBe("top-center");
    expect(layout.huds[1]?.slot).toBe("bottom-center");
    expect(rectsIntersect(layout.huds[0]!.rect, layout.huds[1]!.rect)).toBe(false);
  });

  it("keeps a null placement for a disabled panel without shifting the other", () => {
    const spec = twoPanelSpec("top", "bottom");
    spec.statistics_panels[0]!.enabled = false;
    const layout = solve(spec);
    expect(layout.huds[0]).toBeNull();
    expect(layout.huds[1]?.slot).toBe("bottom-center");
  });

  it("reserves fit padding at both edges for a top and a bottom panel", () => {
    const layout = solve(twoPanelSpec("top", "bottom"));
    const [top, bottom] = layout.huds;
    expect(layout.fitPadding.top).toBeGreaterThanOrEqual(top!.rect.y + top!.rect.height);
    expect(layout.fitPadding.bottom).toBeGreaterThanOrEqual(1080 - bottom!.rect.y);
  });

  it("moves the second panel off the first when their nominal slots collide", () => {
    const spec = twoPanelSpec("top", "left");
    const layout = solve(spec, { viewportW: 360, viewportH: 360 });
    const [first, second] = layout.huds;
    expect(first).not.toBeNull();
    expect(second).not.toBeNull();
    expect(rectsIntersect(first!.rect, second!.rect)).toBe(false);
  });

  it("keeps the elevation overlay and photo card clear of both panels", () => {
    const spec = twoPanelSpec("top", "bottom");
    spec.elevation_chart_overlay = true;
    const layout = solve(spec, { hasActivePhoto: true });
    const rects = [
      layout.huds[0]!.rect,
      layout.huds[1]!.rect,
      layout.elevation!.rect,
      layout.photoCard!.rect,
    ];
    for (let i = 0; i < rects.length; i++) {
      for (let j = i + 1; j < rects.length; j++) {
        expect(rectsIntersect(rects[i]!, rects[j]!)).toBe(false);
      }
    }
  });

  it("reserves activity chip space only for the first enabled panel", () => {
    const spec = twoPanelSpec("top", "bottom");
    const [firstConfig, secondConfig] = spec.statistics_panels;
    const withChip = estimateStatisticsHudSize(firstConfig!, false, true);
    const withoutChip = estimateStatisticsHudSize(secondConfig!, false, false, 1920, null, 1080);
    expect(withChip.width).toBeGreaterThan(withoutChip.width);

    const layout = solve(spec);
    expect(layout.huds[0]!.rect.width).toBe(withChip.width);
    expect(layout.huds[1]!.rect.width).toBe(withoutChip.width);

    spec.statistics_panels[0]!.enabled = false;
    const afterDisable = solve(spec);
    expect(afterDisable.huds[1]!.rect.width).toBe(withChip.width);
  });

  it("never overlaps panels and the elevation overlay across viewports and positions", () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 900, max: 1920 }),
        fc.integer({ min: 600, max: 1080 }),
        fc.constantFrom<[PanelPosition, PanelPosition]>(
          ["top", "bottom"],
          ["bottom", "top"],
          ["top", "left"],
          ["bottom", "right"],
          ["left", "right"],
        ),
        fc.boolean(),
        (viewportW, viewportH, [first, second], elevOverlay) => {
          const spec = twoPanelSpec(first, second);
          spec.elevation_chart_overlay = elevOverlay;
          const layout = solve(spec, { viewportW, viewportH });
          const rects = [layout.huds[0]?.rect, layout.huds[1]?.rect, layout.elevation?.rect].filter(
            (rect): rect is NonNullable<typeof rect> => Boolean(rect),
          );
          for (let i = 0; i < rects.length; i++) {
            for (let j = i + 1; j < rects.length; j++) {
              expect(rectsIntersect(rects[i]!, rects[j]!)).toBe(false);
            }
          }
        },
      ),
      { numRuns: 60 },
    );
  });

  const EXPORT_SIZES: [number, number][] = [
    [1920, 1080],
    [1280, 720],
    [1080, 1080],
    [1080, 1920],
    [720, 1280],
  ];

  it("keeps cards and legend clear of both panels at the export sizes", () => {
    fc.assert(
      fc.property(
        fc.constantFrom(...EXPORT_SIZES),
        fc.constantFrom<[PanelPosition, PanelPosition]>(
          ["top", "bottom"],
          ["bottom", "top"],
          ["top", "left"],
          ["top", "right"],
          ["bottom", "left"],
          ["bottom", "right"],
          ["left", "right"],
        ),
        fc.constantFrom("fit-track" as const, "follow-marker" as const),
        fc.constantFrom("corner" as const, "polaroid" as const, "cinematic" as const),
        fc.boolean(),
        fc.boolean(),
        fc.double({ min: 0.05, max: 0.95, noNaN: true }),
        ([viewportW, viewportH], [first, second], cameraMode, cardStyle, elev, compact, progress) => {
          const spec = twoPanelSpec(first, second);
          spec.camera_mode = cameraMode;
          spec.photo_card_style = cardStyle;
          spec.elevation_chart_overlay = elev;
          spec.color_by = "grade";
          const evaluated = evaluateTimeline([stage], spec, progress);
          const layout = solveStageLayout({
            stages: [stage],
            spec,
            evaluated,
            viewportW,
            viewportH,
            compact,
            isPreview: false,
            hasActivePhoto: true,
            hasActiveChapterCard: true,
            followCamera:
              cameraMode === "follow-marker"
                ? { center: evaluated.markerPosition, zoom: 9.5, pitch: 0, bearing: 0 }
                : undefined,
          });
          const panelRects = layout.huds.map((hud) => hud!.rect);
          const elevationRect = layout.elevation?.rect;
          for (const card of [
            layout.photoCard!.rect,
            layout.chapterCard!.rect,
            layout.colorLegend!.rect,
          ]) {
            for (const panelRect of panelRects) {
              expect(rectsIntersect(card, panelRect)).toBe(false);
            }
            if (elevationRect) expect(rectsIntersect(card, elevationRect)).toBe(false);
          }
        },
      ),
      { numRuns: 400 },
    );
  });
});
