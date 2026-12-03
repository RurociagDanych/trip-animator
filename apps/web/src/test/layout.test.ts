import fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  RESOLUTION_PRESETS,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type ClimbCategory,
  type PanelPosition,
  type RenderSpecV2,
} from "../lib/api/types";
import {
  DOM_PIN_LABEL_METRICS,
  resolveClimbPinLabels,
  truncatePinLabel,
} from "../lib/geo/climb-names";
import { formatElevation, parseResolutionPreset } from "../lib/geo/format";
import {
  projectLngLatToScreen,
  estimateStatisticsHudSize,
  rectsIntersect,
  solveStageLayout,
} from "../lib/geo/layout";
import {
  evaluateTimeline,
  type ClimbProgressMarker,
  type TimelinePoint,
  type TimelineStage,
} from "../lib/geo/timeline";
import { LONG_MAP_CREDITS, SHORT_MAP_CREDITS, overlappingPairs, solveScenario, type OverlayScenario } from "./overlay-layout-scenarios";

function holdElevationChart(spec: RenderSpecV2, enabled: boolean): void {
  const holder = spec.statistics_panels.find((panel) => panel.position === "top" || panel.position === "bottom");
  if (holder) holder.elevation_chart = enabled;
}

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
          holdElevationChart(spec, elevOverlay);
          spec.statistics_panels[0]!.position = position;
          spec.statistics_panels[0]!.scale = scale;

          const evaluated = evaluateTimeline([stage], spec, 0.5);
          const layout = solveStageLayout({
            stages: [stage],
            spec,
            evaluated,
            viewportW,
            viewportH,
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

  it("avoids self-overlap between HUD, elevation chart, photo card, and watermark across 1920x1080 and 1080x1920", () => {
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
        holdElevationChart(spec, true);
        spec.statistics_panels[0]!.enabled = true;
        spec.statistics_panels[0]!.position = pos;

        const evaluated = evaluateTimeline([stage], spec, 0.5);
        const layout = solveStageLayout({
          stages: [stage],
          spec,
          evaluated,
          viewportW: vp.w,
          viewportH: vp.h,
          isPreview: true,
          hasActivePhoto: true,
        });

        const boxes = [
          layout.huds[0]?.rect,
          layout.photoCard?.rect,
          layout.watermarkRect,
        ].filter((b): b is NonNullable<typeof b> => Boolean(b));

        for (let i = 0; i < boxes.length; i++) {
          for (let j = i + 1; j < boxes.length; j++) {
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
        holdElevationChart(spec, true);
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

  it("keeps the elevation chart and photo card clear of both panels", () => {
    const spec = twoPanelSpec("top", "bottom");
    holdElevationChart(spec, true);
    const layout = solve(spec, { hasActivePhoto: true });
    const rects = [
      layout.huds[0]!.rect,
      layout.huds[1]!.rect,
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
    const withChip = estimateStatisticsHudSize(firstConfig!, true);
    const withoutChip = estimateStatisticsHudSize(secondConfig!, false, 1920, 1080);
    expect(withChip.width).toBeGreaterThan(withoutChip.width);

    const layout = solve(spec);
    expect(layout.huds[0]!.rect.width).toBe(withChip.width);
    expect(layout.huds[1]!.rect.width).toBe(withoutChip.width);

    spec.statistics_panels[0]!.enabled = false;
    const afterDisable = solve(spec);
    expect(afterDisable.huds[1]!.rect.width).toBe(withChip.width);
  });

  it("never overlaps panels and the elevation chart across viewports and positions", () => {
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
          holdElevationChart(spec, elevOverlay);
          const layout = solve(spec, { viewportW, viewportH });
          const rects = [layout.huds[0]?.rect, layout.huds[1]?.rect].filter(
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
        fc.double({ min: 0.05, max: 0.95, noNaN: true }),
        ([viewportW, viewportH], [first, second], cameraMode, cardStyle, elev, progress) => {
          const spec = twoPanelSpec(first, second);
          spec.camera_mode = cameraMode;
          spec.photo_card_style = cardStyle;
          holdElevationChart(spec, elev);
          spec.color_by = "grade";
          const evaluated = evaluateTimeline([stage], spec, progress);
          const layout = solveStageLayout({
            stages: [stage],
            spec,
            evaluated,
            viewportW,
            viewportH,
            isPreview: false,
            hasActivePhoto: true,
            hasActiveChapterCard: true,
            followCamera:
              cameraMode === "follow-marker"
                ? { center: evaluated.markerPosition, zoom: 9.5, pitch: 0, bearing: 0 }
                : undefined,
          });
          const panelRects = layout.huds.map((hud) => hud!.rect);
          for (const card of [
            layout.photoCard!.rect,
            layout.chapterCard!.rect,
            layout.colorLegend!.rect,
          ]) {
            for (const panelRect of panelRects) {
              expect(rectsIntersect(card, panelRect)).toBe(false);
            }
          }
        },
      ),
      { numRuns: 400 },
    );
  });
});

describe("Climb callout width and placement with summit names", () => {
  const stage = makeLinearStage([
    makePoint(0.4512, 0.2173, 0, 0),
    makePoint(0.7113, 0.3552, 15_000, 1500),
  ]);

  function allOverlaySpec(preset: (typeof RESOLUTION_PRESETS)[number]): RenderSpecV2 {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.resolution = preset;
    spec.color_by = "grade";
    holdElevationChart(spec, true);
    spec.show_chapter_cards = true;
    spec.show_finale_poster = true;
    spec.show_climb_callouts = true;
    return spec;
  }

  interface Variant {
    name: string;
    isPreview: boolean;
    follow: boolean;
    configure: (spec: RenderSpecV2) => void;
  }

  const variants: Variant[] = [
    { name: "single panel", isPreview: false, follow: false, configure: () => {} },
    { name: "preview with watermark", isPreview: true, follow: false, configure: () => {} },
    {
      name: "two panels",
      isPreview: false,
      follow: false,
      configure: (spec) => {
        spec.statistics_panels = [
          { ...createDefaultStatisticsPanelConfig(), position: "top" },
          { ...createDefaultStatisticsPanelConfig(), position: "bottom" },
        ];
      },
    },
    {
      name: "two panels with weather rows and watermark",
      isPreview: true,
      follow: false,
      configure: (spec) => {
        spec.statistics_panels = [
          {
            ...createDefaultStatisticsPanelConfig(),
            position: "top",
            metrics: ["trip-day", "weather-temperature", "weather-conditions", "weather-wind"],
          },
          { ...createDefaultStatisticsPanelConfig(), position: "bottom" },
        ];
      },
    },
    {
      name: "follow camera with climb markers",
      isPreview: false,
      follow: true,
      configure: (spec) => {
        spec.camera_mode = "follow-marker";
      },
    },
  ];

  const FOLLOW_ZOOM = 12;
  const FOLLOW_PX_PER_DEG = (512 * 2 ** FOLLOW_ZOOM) / 360;

  function climbMarker(
    id: string,
    summitName: string,
    summitElevM: number,
    position: [number, number],
    category: ClimbCategory,
  ): ClimbProgressMarker {
    return {
      id,
      stageId: stage.id,
      name: "Generated",
      summitName,
      category,
      startDistM: 0,
      endDistM: 1,
      startProgress: 0,
      endProgress: 1,
      summitProgress: 0.5,
      summitPosition: position,
      summitElevM,
      distanceM: 1,
      elevationGainM: 1,
      avgGradePct: 1,
      maxGradePct: 1,
      fietsScore: 1,
      reached: true,
      active: true,
    };
  }

  const MIN_PLACED: Record<(typeof RESOLUTION_PRESETS)[number], number> = {
    "1280x720": 150,
    "1920x1080": 200,
    "1080x1080": 150,
    "1080x1350": 150,
    "1080x1920": 200,
    "720x1280": 100,
    "720x900": 50,
    "720x720": 10,
  };
  const CATEGORIES: ClimbCategory[] = ["HC", "Cat 1", "Cat 2", "Cat 3", "Cat 4"];

  it("keeps callouts and pin labels apart from every other overlay with widths in range for names of 1 to 40 characters", () => {
    const summitName = fc
      .integer({ min: 1, max: 40 })
      .chain((length) => fc.string({ minLength: length, maxLength: length }))
      .filter((name) => name.trim().length >= 1);
    const target = fc.record({
      fx: fc.double({ min: 0.05, max: 0.95, noNaN: true }),
      fy: fc.double({ min: 0.05, max: 0.95, noNaN: true }),
      name: summitName,
      elevM: fc.integer({ min: 0, max: 8848 }),
      category: fc.constantFrom(...CATEGORIES),
    });
    const placedByPreset = new Map<string, number>();
    const widths = new Set<number>();

    for (const preset of RESOLUTION_PRESETS) {
      const { width: w, height: h } = parseResolutionPreset(preset);
      for (const variant of variants) {
        const spec = allOverlaySpec(preset);
        variant.configure(spec);
        const evaluated = evaluateTimeline([stage], spec, 0.5);
        fc.assert(
          fc.property(fc.array(target, { minLength: 1, maxLength: 4 }), (targets) => {
            const follow = variant.follow
              ? {
                  center: evaluated.markerPosition,
                  zoom: FOLLOW_ZOOM,
                  pitch: 0,
                  bearing: 0,
                }
              : undefined;
            const markers = targets.map((t, i) =>
              climbMarker(
                `c${i}`,
                t.name,
                t.elevM,
                [
                  evaluated.markerPosition[0] + ((t.fx - 0.5) * w) / FOLLOW_PX_PER_DEG,
                  evaluated.markerPosition[1] - ((t.fy - 0.5) * h) / FOLLOW_PX_PER_DEG,
                ],
                t.category,
              ),
            );
            const layout = solveStageLayout({
              stages: [stage],
              spec,
              evaluated,
              viewportW: w,
              viewportH: h,
              isPreview: variant.isPreview,
              hasActivePhoto: true,
              hasActiveChapterCard: true,
              hasActiveFinalePoster: true,
              ...(follow
                ? { climbMarkers: markers, followCamera: follow }
                : {
                    climbCalloutTargets: targets.map((t, i) => ({
                      id: `c${i}`,
                      screenX: t.fx * w,
                      screenY: t.fy * h,
                      summitName: t.name,
                      elevLabel: formatElevation(t.elevM, spec.units),
                    })),
                  }),
            });
            const others = [
              ...layout.huds.map((hud) => hud?.rect),
              layout.colorLegend?.rect,
              layout.photoCard?.rect,
              layout.chapterCard?.rect,
              layout.finalePoster?.rect,
              layout.watermarkRect,
            ].filter((r): r is NonNullable<typeof r> => Boolean(r));
            const callouts = layout.climbCallouts.map((c) => c.rect);
            placedByPreset.set(preset, (placedByPreset.get(preset) ?? 0) + callouts.length);
            for (const rect of callouts) {
              widths.add(rect.width);
              expect(rect.width).toBeGreaterThanOrEqual(136);
              expect(rect.width).toBeLessThanOrEqual(200);
              expect(rect.x).toBeGreaterThanOrEqual(0);
              expect(rect.x + rect.width).toBeLessThanOrEqual(w);
              expect(rect.y).toBeGreaterThanOrEqual(0);
              expect(rect.y + rect.height).toBeLessThanOrEqual(h);
              for (const other of others) expect(rectsIntersect(rect, other)).toBe(false);
            }
            for (let i = 0; i < callouts.length; i++) {
              for (let j = i + 1; j < callouts.length; j++) {
                expect(rectsIntersect(callouts[i]!, callouts[j]!)).toBe(false);
              }
            }

            const pinCenters = follow
              ? markers.map((m) => ({
                  marker: m,
                  ...projectLngLatToScreen(
                    m.summitPosition,
                    follow.center,
                    follow.zoom,
                    follow.pitch,
                    follow.bearing,
                    w,
                    h,
                    layout.followPadding,
                  ),
                }))
              : markers.map((m, i) => ({
                  marker: m,
                  x: targets[i]!.fx * w,
                  y: targets[i]!.fy * h,
                  visible: true,
                }));
            const pins = pinCenters
              .filter((pin) => pin.visible)
              .map(({ marker, x, y }) => ({
                id: marker.id,
                category: marker.category,
                x,
                y,
                label: truncatePinLabel(marker.summitName!),
              }));
            const obstacles = [
              ...others,
              ...layout.climbCallouts.map((slot) => ({ ...slot.rect, ownerId: slot.id })),
            ];
            const shown = resolveClimbPinLabels(pins, DOM_PIN_LABEL_METRICS, obstacles);
            const boxes = pins
              .filter((pin) => shown.has(pin.id))
              .map((pin) => {
                const width = pin.label.length * DOM_PIN_LABEL_METRICS.charPx;
                return {
                  id: pin.id,
                  rect: {
                    x: pin.x - width / 2,
                    y: pin.y - DOM_PIN_LABEL_METRICS.rise - DOM_PIN_LABEL_METRICS.height,
                    width,
                    height: DOM_PIN_LABEL_METRICS.height,
                  },
                };
              });
            for (const box of boxes) {
              for (const other of others) expect(rectsIntersect(box.rect, other)).toBe(false);
              for (const slot of layout.climbCallouts) {
                if (slot.id !== box.id) expect(rectsIntersect(box.rect, slot.rect)).toBe(false);
              }
            }
            for (let i = 0; i < boxes.length; i++) {
              for (let j = i + 1; j < boxes.length; j++) {
                expect(rectsIntersect(boxes[i]!.rect, boxes[j]!.rect)).toBe(false);
              }
            }
          }),
          { numRuns: 40, seed: 20260101 },
        );
      }
    }

    for (const preset of RESOLUTION_PRESETS) {
      expect(placedByPreset.get(preset) ?? 0).toBeGreaterThanOrEqual(MIN_PLACED[preset]);
    }
    expect(widths.size).toBeGreaterThanOrEqual(5);
    expect(Math.min(...widths)).toBe(136);
    expect(Math.max(...widths)).toBeLessThanOrEqual(200);
  });

  it("places callouts with short summit names identically to unnamed-width callouts without overlap", () => {
    for (const preset of RESOLUTION_PRESETS) {
      const { width: w, height: h } = parseResolutionPreset(preset);
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "fit-track";
      spec.resolution = preset;
      holdElevationChart(spec, true);
      spec.show_chapter_cards = true;
      spec.show_finale_poster = true;
      spec.show_climb_callouts = true;
      const evaluated = evaluateTimeline([stage], spec, 0.5);
      const namedLayout = solveStageLayout({
        stages: [stage],
        spec,
        evaluated,
        viewportW: w,
        viewportH: h,
        isPreview: false,
        hasActivePhoto: true,
        hasActiveChapterCard: true,
        hasActiveFinalePoster: true,
        climbCalloutTargets: [
          { id: "a", screenX: w * 0.3, screenY: h * 0.3, summitName: "Stelvio", elevLabel: "2,758 m" },
          { id: "b", screenX: w * 0.34, screenY: h * 0.33, summitName: "Gavia", elevLabel: "2,621 m" },
          { id: "c", screenX: w * 0.7, screenY: h * 0.6, summitName: "Mortirolo", elevLabel: "1,852 m" },
        ],
      });
      const unnamedLayout = solveStageLayout({
        stages: [stage],
        spec,
        evaluated,
        viewportW: w,
        viewportH: h,
        isPreview: false,
        hasActivePhoto: true,
        hasActiveChapterCard: true,
        hasActiveFinalePoster: true,
        climbCalloutTargets: [
          { id: "a", screenX: w * 0.3, screenY: h * 0.3 },
          { id: "b", screenX: w * 0.34, screenY: h * 0.33 },
          { id: "c", screenX: w * 0.7, screenY: h * 0.6 },
        ],
      });
      expect(namedLayout.climbCallouts.length).toBeGreaterThan(0);
      expect(namedLayout.climbCallouts).toEqual(unnamedLayout.climbCallouts);
      for (let i = 0; i < namedLayout.climbCallouts.length; i++) {
        for (let j = i + 1; j < namedLayout.climbCallouts.length; j++) {
          expect(
            rectsIntersect(namedLayout.climbCallouts[i]!.rect, namedLayout.climbCallouts[j]!.rect),
          ).toBe(false);
        }
      }
    }
  });

  it("scales summit callouts proportionally and prevents inter-pill overlaps across clustered anchors", () => {
    const clusterTargets = Array.from({ length: 6 }, (_, idx) => ({
      id: `s-${idx + 1}`,
      screenX: 600 + (idx % 3) * 22,
      screenY: 340 + Math.floor(idx / 3) * 18,
      summitName: `Peak ${idx + 1}`,
      elevLabel: `${2100 + idx * 90} m`,
    }));
    for (const scale of [0.75, 1.0, 2.0]) {
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "fit-track";
      spec.resolution = "1280x720";
      spec.show_climb_callouts = true;
      spec.climb_callout_scale = scale;
      const evaluated = evaluateTimeline([stage], spec, 0.5);
      const layout = solveStageLayout({
        stages: [stage],
        spec,
        evaluated,
        viewportW: 1280,
        viewportH: 720,
        isPreview: false,
        hasActivePhoto: false,
        hasActiveChapterCard: false,
        hasActiveFinalePoster: false,
        climbCalloutTargets: clusterTargets,
      });
      expect(layout.climbCallouts.length).toBe(6);
      const expectedPillGap = Math.max(6, Math.round(8 * Math.min(1.5, scale)));
      for (const slot of layout.climbCallouts) {
        expect(slot.scale).toBeCloseTo(scale, 5);
        expect(slot.rect.height).toBe(Math.round(32 * scale));
        expect(slot.rect.width).toBe(Math.round(136 * scale));
        expect(slot.rect.x).toBeGreaterThanOrEqual(12);
        expect(slot.rect.y).toBeGreaterThanOrEqual(12);
        expect(slot.rect.x + slot.rect.width).toBeLessThanOrEqual(1280 - 12);
        expect(slot.rect.y + slot.rect.height).toBeLessThanOrEqual(720 - 12);
      }
      for (let i = 0; i < layout.climbCallouts.length; i++) {
        for (let j = i + 1; j < layout.climbCallouts.length; j++) {
          expect(
            rectsIntersect(
              layout.climbCallouts[i]!.rect,
              layout.climbCallouts[j]!.rect,
              expectedPillGap,
            ),
          ).toBe(false);
        }
      }
    }
  });

  it("keeps a single edge-near callout off its own anchor dot and stable when a distant summit enters", () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.resolution = "1280x720";
    spec.show_climb_callouts = true;
    spec.climb_callout_scale = 1.0;
    const evaluated = evaluateTimeline([stage], spec, 0.5);

    const single = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      isPreview: false,
      hasActivePhoto: false,
      hasActiveChapterCard: false,
      hasActiveFinalePoster: false,
      climbCalloutTargets: [
        { id: "edge-1", screenX: 640, screenY: 20, summitName: "Col du Galibier", elevLabel: "2,642 m" },
      ],
    });
    expect(single.climbCallouts).toHaveLength(1);
    const pill = single.climbCallouts[0]!.rect;
    const coversOwnAnchor =
      640 >= pill.x && 640 <= pill.x + pill.width && 20 >= pill.y && 20 <= pill.y + pill.height;
    expect(coversOwnAnchor).toBe(false);

    const withDistant = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      isPreview: false,
      hasActivePhoto: false,
      hasActiveChapterCard: false,
      hasActiveFinalePoster: false,
      climbCalloutTargets: [
        { id: "edge-1", screenX: 640, screenY: 20, summitName: "Col du Galibier", elevLabel: "2,642 m" },
        { id: "far-2", screenX: 1120, screenY: 600, summitName: "Stelvio", elevLabel: "2,758 m" },
      ],
    });
    const firstAfter = withDistant.climbCallouts.find((c) => c.id === "edge-1");
    expect(firstAfter?.rect).toEqual(pill);
  });

  it("handles portrait 9:16 saturation at 2x scale without obstacle overlap and prioritizes harder climbs", () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.resolution = "720x1280";
    spec.show_climb_callouts = true;
    spec.climb_callout_scale = 2.0;
    const evaluated = evaluateTimeline([stage], spec, 0.5);

    const denseTargets = [
      ...Array.from({ length: 12 }, (_, idx) => ({
        id: `cat4-${idx}`,
        screenX: 340 + (idx % 3) * 14,
        screenY: 540 + Math.floor(idx / 3) * 14,
        summitName: `Minor Hill ${idx + 1}`,
        elevLabel: "900 m",
        category: "Cat 4" as const,
      })),
      {
        id: "hc-summit",
        screenX: 350,
        screenY: 550,
        summitName: "Col du Tourmalet",
        elevLabel: "2,115 m",
        category: "HC" as const,
      },
    ];

    const layout = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 720,
      viewportH: 1280,
      isPreview: false,
      hasActivePhoto: true,
      hasActiveChapterCard: true,
      hasActiveFinalePoster: false,
      climbCalloutTargets: denseTargets,
    });

    expect(layout.climbCallouts.length).toBeGreaterThan(0);
    expect(layout.climbCallouts.some((slot) => slot.id === "hc-summit")).toBe(true);
    const staticObstacles = [
      ...layout.huds.filter((h): h is NonNullable<typeof h> => h !== null).map((h) => h.rect),
      ...(layout.photoCard ? [layout.photoCard.rect] : []),
      ...(layout.chapterCard ? [layout.chapterCard.rect] : []),
    ];
    for (let i = 0; i < layout.climbCallouts.length; i++) {
      const a = layout.climbCallouts[i]!;
      expect(a.rect.x).toBeGreaterThanOrEqual(12);
      expect(a.rect.y).toBeGreaterThanOrEqual(12);
      expect(a.rect.x + a.rect.width).toBeLessThanOrEqual(720 - 12);
      expect(a.rect.y + a.rect.height).toBeLessThanOrEqual(1280 - 12);
      for (const obs of staticObstacles) {
        expect(rectsIntersect(a.rect, obs, 6)).toBe(false);
      }
      for (let j = i + 1; j < layout.climbCallouts.length; j++) {
        expect(rectsIntersect(a.rect, layout.climbCallouts[j]!.rect, 12)).toBe(false);
      }
    }
  });

  it("builds callouts only for named climb markers when placing from the follow camera", () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.show_climb_callouts = true;
    const evaluated = evaluateTimeline([stage], spec, 0.5);
    const marker = (id: string, summitName: string | null) => ({
      id,
      stageId: stage.id,
      name: "Generated",
      summitName,
      category: "Cat 2" as const,
      startDistM: 0,
      endDistM: 1,
      startProgress: 0,
      endProgress: 1,
      summitProgress: 0.5,
      summitPosition: evaluated.markerPosition,
      summitElevM: 1500,
      distanceM: 1,
      elevationGainM: 1,
      avgGradePct: 1,
      maxGradePct: 1,
      fietsScore: 1,
      reached: true,
      active: true,
    });
    const layout = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1920,
      viewportH: 1080,
      isPreview: false,
      hasActivePhoto: false,
      climbMarkers: [marker("named", "Stelvio"), marker("unnamed", null)],
      followCamera: { center: evaluated.markerPosition, zoom: 12, pitch: 0, bearing: 0 },
    });
    expect(layout.climbCallouts.map((c) => c.id)).toEqual(["named"]);
  });
});

describe("chapter card position", () => {
  const FRAME_W = 1920;
  const FRAME_H = 1080;
  const EDGE = 12;
  const GAP = 12;
  const base: OverlayScenario = {
    width: FRAME_W,
    height: FRAME_H,
    firstPanel: "top",
    secondPanel: null,
    chapterCard: true,
    watermark: false,
  };

  function solveCard(overrides: Partial<OverlayScenario>) {
    const layout = solveScenario({ ...base, ...overrides });
    const card = layout.chapterCard;
    expect(card).not.toBeNull();
    return { layout, rect: card!.rect };
  }

  it.each([
    ["top", "top"],
    ["top", "bottom"],
    ["bottom", "top"],
    ["bottom", "bottom"],
  ] as const)("centers the %s card next to a %s panel", (chapterCardPosition, firstPanel) => {
    const { rect } = solveCard({ chapterCardPosition, firstPanel });
    expect(Math.abs(rect.x - (FRAME_W - rect.width) / 2)).toBeLessThanOrEqual(1);
  });

  it("puts a top card 12 px below a top panel", () => {
    const { layout, rect } = solveCard({ chapterCardPosition: "top", firstPanel: "top" });
    const hud = layout.huds[0]!.rect;
    expect(rect.y).toBe(hud.y + hud.height + GAP);
  });

  it("puts a top card at the edge margin when the panel is on the bottom edge", () => {
    const { rect } = solveCard({ chapterCardPosition: "top", firstPanel: "bottom" });
    expect(rect.y).toBe(EDGE);
  });

  it("puts a bottom card 12 px above a bottom panel", () => {
    const { layout, rect } = solveCard({ chapterCardPosition: "bottom", firstPanel: "bottom" });
    expect(rect.y + rect.height).toBe(layout.huds[0]!.rect.y - GAP);
  });

  it("puts a bottom card on the bottom margin when the panel is on the top edge", () => {
    const { rect } = solveCard({ chapterCardPosition: "bottom", firstPanel: "top" });
    expect(rect.y + rect.height).toBe(FRAME_H - EDGE);
  });

  it("stays at the edge margin with no panels on a top card", () => {
    const { rect } = solveCard({ chapterCardPosition: "top", firstPanel: "left" });
    expect(rect.y).toBe(EDGE);
  });

  it("defaults to the bottom edge", () => {
    const { rect } = solveCard({ firstPanel: "left" });
    expect(rect.y + rect.height).toBe(FRAME_H - EDGE);
  });

  const MEETING_FRAMES = [
    ["720x1280, bottom card, top panel", 720, 1280, "bottom", "top"],
    ["720x1280, top card, left panel", 720, 1280, "top", "left"],
    ["720x720, bottom card, top panel", 720, 720, "bottom", "top"],
    ["720x720, top card, bottom panel", 720, 720, "top", "bottom"],
  ] as const;

  it.each(MEETING_FRAMES)(
    "keeps the card centered and the photo card clear of it: %s",
    (_name, width, height, chapterCardPosition, firstPanel) => {
      const frame = { width, height, chapterCardPosition, firstPanel, photo: true };
      const withPhoto = solveCard(frame);
      const withoutPhoto = solveCard({ ...frame, photo: false });
      const cardsOff = solveScenario({ ...base, ...frame, chapterCard: false });
      expect(Math.abs(withPhoto.rect.x - (width - withPhoto.rect.width) / 2)).toBeLessThanOrEqual(1);
      expect(withPhoto.rect).toEqual(withoutPhoto.rect);
      expect(rectsIntersect(withPhoto.rect, withPhoto.layout.photoCard!.rect)).toBe(false);
      expect(withPhoto.layout.photoCard!.rect).not.toEqual(cardsOff.photoCard!.rect);
    },
  );

  it.each(MEETING_FRAMES)(
    "does not move the photo card when the chapter card fades in or out: %s",
    (_name, width, height, chapterCardPosition, firstPanel) => {
      const frame = { width, height, chapterCardPosition, firstPanel, photo: true };
      const shown = solveScenario({ ...base, ...frame, chapterCardActive: true });
      const hidden = solveScenario({ ...base, ...frame, chapterCardActive: false });
      expect(shown.chapterCard).not.toBeNull();
      expect(hidden.chapterCard).toBeNull();
      expect(hidden.photoCard!.rect).toEqual(shown.photoCard!.rect);
    },
  );

  it.each(["top", "bottom"] as const)(
    "ignores a panel the solver moved to a rail when anchoring the %s card",
    (edge) => {
      const { layout, rect } = solveCard({
        width: 1280,
        height: 720,
        chapterCardPosition: edge,
        firstPanel: edge,
        secondPanel: edge,
      });
      const [first, second] = layout.huds;
      expect(second!.slot).toBe("right-center");
      if (edge === "top") expect(rect.y).toBe(first!.rect.y + first!.rect.height + GAP);
      else expect(rect.y + rect.height).toBe(first!.rect.y - GAP);
    },
  );

  it("anchors below the lowest of several top-edge panels", () => {
    const { layout, rect } = solveCard({ chapterCardPosition: "top", firstPanel: "top", secondPanel: "top" });
    const bottoms = layout.huds.map((hud) => hud!.rect.y + hud!.rect.height);
    expect(layout.huds.every((hud) => hud!.slot.startsWith("top"))).toBe(true);
    expect(rect.y).toBe(Math.max(...bottoms) + GAP);
  });

  it("stacks a bottom card above a long map credit with a 12 px gap", () => {
    const { layout, rect } = solveCard({
      chapterCardPosition: "bottom",
      firstPanel: "left",
      mapCredits: LONG_MAP_CREDITS,
    });
    const credit = layout.mapCreditRect!;
    expect(Math.abs(rect.x - (FRAME_W - rect.width) / 2)).toBeLessThanOrEqual(1);
    expect(rect.x < credit.x + credit.width && credit.x < rect.x + rect.width).toBe(true);
    expect(rect.y + rect.height).toBe(credit.y - GAP);
  });

  it("stacks a bottom card above the higher of a bottom panel and the map credit", () => {
    const { layout, rect } = solveCard({
      chapterCardPosition: "bottom",
      firstPanel: "bottom",
      mapCredits: LONG_MAP_CREDITS,
    });
    const credit = layout.mapCreditRect!;
    const panel = layout.huds[0]!.rect;
    expect(rect.y + rect.height).toBe(Math.min(credit.y, panel.y) - GAP);
    expect(rectsIntersect(rect, credit)).toBe(false);
    expect(rectsIntersect(rect, panel)).toBe(false);
  });

  it("keeps the photo card in place during the finale whether the chapter card is shown or not", () => {
    const scenario: OverlayScenario = {
      width: 720,
      height: 900,
      firstPanel: "top",
      secondPanel: "top",
      chapterCard: true,
      chapterCardScale: 2,
      chapterCardPosition: "bottom",
      watermark: false,
      photo: true,
      followCamera: true,
      finale: true,
      mapCredits: LONG_MAP_CREDITS,
    };
    const shown = solveScenario({ ...scenario, chapterCardActive: true });
    const hidden = solveScenario({ ...scenario, chapterCardActive: false });
    expect(shown.finalePoster).not.toBeNull();
    expect(shown.photoCard!.rect).toEqual(hidden.photoCard!.rect);
  });

  it.each([true, false])("re-places the photo card when the finale poster hides the chapter card (active %s)", (chapterCardActive) => {
    const scenario: OverlayScenario = {
      chapterCardActive,
      width: 720,
      height: 720,
      firstPanel: "top",
      secondPanel: "left",
      chart: { panel: "first", side: "left", scale: 0.5 },
      chapterCard: true,
      chapterCardScale: 1,
      chapterCardPosition: "bottom",
      watermark: false,
      colorLegend: true,
      photo: true,
      finale: true,
      mapCredits: SHORT_MAP_CREDITS,
    };
    const layout = solveScenario(scenario);
    expect(layout.chapterCard).toBeNull();
    expect(layout.photoCard).not.toBeNull();
    expect(overlappingPairs(layout)).toEqual([]);
  });


  describe("crowded frames", () => {
    const crowded: OverlayScenario = {
      width: 720,
      height: 720,
      firstPanel: "top",
      secondPanel: "top",
      chart: { panel: "second", side: "left", scale: 0.5 },
      chapterCard: true,
      chapterCardScale: 2,
      chapterCardPosition: "top",
      watermark: false,
      photo: true,
      mapCredits: SHORT_MAP_CREDITS,
    };

    it("drops the chapter card when the photo card can only avoid it by overlapping it", () => {
      const layout = solveScenario(crowded);
      const withoutCards = solveScenario({ ...crowded, chapterCard: false });
      expect(layout.chapterCard).toBeNull();
      expect(layout.photoCard!.rect).toEqual(withoutCards.photoCard!.rect);
      expect(overlappingPairs(layout)).toEqual([]);
    });

    it("drops the chapter card when the photo card would otherwise land on a fixed obstacle", () => {
      const withLegend = { ...crowded, colorLegend: true };
      const layout = solveScenario(withLegend);
      const withoutCards = solveScenario({ ...withLegend, chapterCard: false });
      expect(layout.chapterCard).toBeNull();
      expect(layout.photoCard!.rect).toEqual(withoutCards.photoCard!.rect);
      expect(overlappingPairs(layout)).toEqual([]);
    });
  });

  it("stacks a top card 12 px below the color legend that sits under it", () => {
    const { layout, rect } = solveCard({
      width: 1080,
      height: 1080,
      chapterCardPosition: "top",
      firstPanel: "left",
      chapterCardScale: 1,
      colorLegend: true,
    });
    const legend = layout.colorLegend!.rect;
    expect(rect.x < legend.x + legend.width && legend.x < rect.x + rect.width).toBe(true);
    expect(rect.y).toBe(legend.y + legend.height + GAP);
  });

  it("stacks a top card 12 px below a watermark that moved to the top edge", () => {
    const { layout, rect } = solveCard({
      width: 720,
      height: 720,
      chapterCardPosition: "top",
      firstPanel: "bottom",
      secondPanel: "bottom",
      watermark: true,
      mapCredits: SHORT_MAP_CREDITS,
    });
    const mark = layout.watermarkRect!;
    expect(mark.y).toBe(EDGE);
    expect(rect.y).toBe(mark.y + mark.height + GAP);
  });

  it("recomputes the stack for the shrunk card size", () => {
    const { layout, rect } = solveCard({
      width: 1080,
      height: 1080,
      chapterCardPosition: "top",
      firstPanel: "top",
      secondPanel: "top",
      chart: { panel: "first", side: "left", scale: 0.5 },
      chapterCardScale: 2,
      colorLegend: true,
    });
    const legend = layout.colorLegend!.rect;
    const unshrunkScale = 2 * 1.6;
    expect(layout.chapterCard!.scale).toBeLessThan(unshrunkScale);
    expect(rect.y).toBe(legend.y + legend.height + GAP);
    for (const hud of layout.huds) expect(rectsIntersect(rect, hud!.rect)).toBe(false);
    expect(rectsIntersect(rect, legend)).toBe(false);
  });

  it("anchors a bottom card to the edge when the only bottom panel was moved to a rail", () => {
    const { layout, rect } = solveCard({
      width: 720,
      height: 720,
      chapterCardPosition: "bottom",
      firstPanel: "left",
      secondPanel: "bottom",
      mapCredits: SHORT_MAP_CREDITS,
    });
    expect(layout.huds[1]!.slot).toBe("right-center");
    expect(rect.y + rect.height).toBe(layout.mapCreditRect!.y - GAP);
  });
});

describe("projectLngLatToScreen opticalScale parity", () => {
  it("scales around viewport center with asymmetric padding and pitch, diverging from naive zoom+log2(scale)", () => {
    const W = 1920;
    const H = 1080;
    const padding = { top: 48, bottom: 160, left: 20, right: 36 };
    const pitch = 45;
    const bearing = 32;
    const baseZoom = 12.2;
    const opticalScale = 1.4;
    const center: [number, number] = [8.25, 46.55];
    const target: [number, number] = [8.268, 46.562];

    const raw = projectLngLatToScreen(target, center, baseZoom, pitch, bearing, W, H, padding, 1);
    const optical = projectLngLatToScreen(
      target,
      center,
      baseZoom,
      pitch,
      bearing,
      W,
      H,
      padding,
      opticalScale,
    );
    const naiveZoom = projectLngLatToScreen(
      target,
      center,
      baseZoom + Math.log2(opticalScale),
      pitch,
      bearing,
      W,
      H,
      padding,
      1,
    );

    expect(optical.visible).toBe(true);
    expect(optical.x).toBeCloseTo(W / 2 + (raw.x - W / 2) * opticalScale, 10);
    expect(optical.y).toBeCloseTo(H / 2 + (raw.y - H / 2) * opticalScale, 10);
    expect(Math.abs(optical.y - naiveZoom.y)).toBeGreaterThan(5);
  });

  it("preserves exact preview vs export scale invariance under opticalScale", () => {
    const overlayScale = 0.5;
    const frameW = 1920;
    const frameH = 1080;
    const vpW = frameW * overlayScale;
    const vpH = frameH * overlayScale;
    const framePad = { top: 48, bottom: 160, left: 24, right: 24 };
    const vpPad = {
      top: framePad.top * overlayScale,
      bottom: framePad.bottom * overlayScale,
      left: framePad.left * overlayScale,
      right: framePad.right * overlayScale,
    };
    const mapZoom = 11.4;
    const opticalScale = 1.35;
    const center: [number, number] = [8.25, 46.55];
    const target: [number, number] = [8.272, 46.564];

    const frameProj = projectLngLatToScreen(
      target,
      center,
      mapZoom - Math.log2(overlayScale),
      40,
      18,
      frameW,
      frameH,
      framePad,
      opticalScale,
    );
    const previewProj = projectLngLatToScreen(
      target,
      center,
      mapZoom,
      40,
      18,
      vpW,
      vpH,
      vpPad,
      opticalScale,
    );

    expect(frameProj.visible).toBe(true);
    expect(previewProj.visible).toBe(true);
    expect(frameProj.x).toBeCloseTo(previewProj.x / overlayScale, 8);
    expect(frameProj.y).toBeCloseTo(previewProj.y / overlayScale, 8);
  });
});
