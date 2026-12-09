import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, type RenderSpecV2 } from "../lib/api/types";
import {
  buildDeckOverlayProps,
  buildElevationCurtainData,
  buildElevationCurtainLayers,
  createArrayStabilizer,
} from "../lib/geo/map-config";
import {
  evaluateTimeline,
  sliceStageColorByPaths,
  sliceStageColorByPathsLinear,
  sliceStagePath,
  sliceStagePathLinear,
  type TimelinePoint,
  type TimelineStage,
  type VisiblePathSegment,
} from "../lib/geo/timeline";

function makeStage(id: string, startDistM: number, startElapsedS: number, n: number): TimelineStage {
  const points: TimelinePoint[] = [];
  for (let i = 0; i < n; i++) {
    points.push({
      lat: 0.1 + i * 0.001 + startDistM * 1e-6,
      lon: 0.2 + i * 0.002,
      lonUnwrapped: 0.2 + i * 0.002,
      elevM: 1000 + (i % 7) * 30,
      cumDistM: i * 100,
      globalDistM: startDistM + i * 100,
      speedMps: 2 + (i % 11),
      gradePct: ((i % 9) - 4) * 3,
      hrBpm: 100 + (i % 50),
      watts: 100 + (i % 200),
      elapsedS: i * 10,
      globalElapsedS: startElapsedS + i * (10 + (i % 3)),
      tsUtcMs: null,
      segmentIdx: i < n / 2 ? 0 : 1,
    });
  }
  return {
    id,
    name: id,
    dayIndex: 1,
    stageOrder: 0,
    activityType: "ride",
    color: "#38bdf8",
    transition: "none",
    distanceM: (n - 1) * 100,
    elevationGainM: 100,
    movingSeconds: 100,
    elapsedSeconds: 100,
    hasTimestamps: true,
    points,
  } as unknown as TimelineStage;
}

function makeStages(): TimelineStage[] {
  return [
    makeStage("a", 0, 0, 40),
    makeStage("b", 3900, 400, 40),
    makeStage("c", 7800, 800, 40),
  ];
}

function withoutPoint(index: number): TimelineStage[] {
  const stages = makeStages();
  stages[0]!.points.splice(index, 1);
  return stages;
}

function specWith(overrides: Partial<RenderSpecV2>): RenderSpecV2 {
  return { ...createDefaultRenderSpecV2(), ...overrides };
}

describe("binary-search stage slicing", () => {
  const stage = makeStage("a", 0, 0, 40);
  const last = stage.points[stage.points.length - 1]!;
  const windows: [number, number][] = [
    [0, 0],
    [0, 1950],
    [-50, 5000],
    [stage.points[10]!.globalDistM, stage.points[20]!.globalDistM],
    [stage.points[19]!.globalDistM, stage.points[20]!.globalDistM],
    [stage.points[20]!.globalDistM, stage.points[20]!.globalDistM],
    [last.globalDistM, last.globalDistM + 10],
    [last.globalDistM + 1, last.globalDistM + 100],
    [-100, -1],
    [123.4, 2345.6],
  ];

  it("matches the linear slice in distance metric", () => {
    for (const [lo, hi] of windows) {
      expect(sliceStagePath(stage, lo, hi, false)).toEqual(sliceStagePathLinear(stage, lo, hi, false));
    }
  });

  it("matches the linear slice in time metric", () => {
    const t = (v: number) => v * 0.1 + 3;
    for (const [lo, hi] of windows) {
      expect(sliceStagePath(stage, t(lo), t(hi), true)).toEqual(
        sliceStagePathLinear(stage, t(lo), t(hi), true),
      );
    }
  });

  it("matches the linear slice for every colorBy mode", () => {
    for (const mode of ["grade", "speed", "hr", "watts"] as const) {
      for (const [lo, hi] of windows) {
        expect(sliceStageColorByPaths(stage, lo, hi, false, mode, [1, 2, 3])).toEqual(
          sliceStageColorByPathsLinear(stage, lo, hi, false, mode, [1, 2, 3]),
        );
      }
    }
  });

  it("falls back to the linear slice when metrics are not monotonic", () => {
    const broken = makeStage("x", 0, 0, 20);
    broken.points[8]!.globalDistM = 10;
    for (const [lo, hi] of windows) {
      expect(sliceStagePath(broken, lo, hi, false)).toEqual(sliceStagePathLinear(broken, lo, hi, false));
    }
  });
});

describe("stable visible path identity", () => {
  it("reuses completed stage segments while progress stays inside a later stage", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed", color_by: "stage" });
    const first = evaluateTimeline(stages, spec, 0.7);
    const second = evaluateTimeline(stages, spec, 0.75);
    const doneA = first.visiblePaths.filter((s) => s.stageId === "a");
    expect(doneA.length).toBeGreaterThan(0);
    const secondA = second.visiblePaths.filter((s) => s.stageId === "a");
    doneA.forEach((seg, i) => expect(secondA[i]).toBe(seg));
    const activeFirst = first.visiblePaths.filter((s) => s.stageId === "c");
    const activeSecond = second.visiblePaths.filter((s) => s.stageId === "c");
    expect(activeSecond[0]).not.toBe(activeFirst[0]);
  });

  it("reuses completed stage segments in colorBy mode", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed", color_by: "grade" });
    const first = evaluateTimeline(stages, spec, 0.7);
    const second = evaluateTimeline(stages, spec, 0.75);
    const doneA = first.visiblePaths.filter((s) => s.stageId === "a");
    const secondA = second.visiblePaths.filter((s) => s.stageId === "a");
    expect(doneA.length).toBeGreaterThan(0);
    doneA.forEach((seg, i) => expect(secondA[i]).toBe(seg));
  });

  it("does not serve a stale slice after the stage points change", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed", color_by: "stage" });
    const before = evaluateTimeline(stages, spec, 0.9);
    const lenBefore = before.visiblePaths.filter((s) => s.stageId === "a").flatMap((s) => s.path).length;
    stages[0] = makeStage("a", 0, 0, 20);
    const after = evaluateTimeline(stages, spec, 0.9);
    const lenAfter = after.visiblePaths.filter((s) => s.stageId === "a").flatMap((s) => s.path).length;
    expect(lenAfter).toBeLessThan(lenBefore);
  });

  it("gives per-stage colors their own cache entries", () => {
    const stages = makeStages();
    const a = evaluateTimeline(stages, specWith({ visibility_mode: "traversed", stage_colors: { a: "#ff0000" } }), 0.9);
    const b = evaluateTimeline(stages, specWith({ visibility_mode: "traversed", stage_colors: { a: "#00ff00" } }), 0.9);
    expect(a.visiblePaths.find((s) => s.stageId === "a")!.color).toEqual([255, 0, 0]);
    expect(b.visiblePaths.find((s) => s.stageId === "a")!.color).toEqual([0, 255, 0]);
  });
});

describe("deck overlay data stability", () => {
  it("returns the previous array while elements are equal", () => {
    const stabilize = createArrayStabilizer<{ id: string; position: [number, number] }>(
      (a, b) => a.id === b.id && a.position[0] === b.position[0] && a.position[1] === b.position[1],
    );
    const one = stabilize([{ id: "p", position: [1, 2] }]);
    expect(stabilize([{ id: "p", position: [1, 2] }])).toBe(one);
    expect(stabilize([{ id: "p", position: [1, 3] }])).not.toBe(one);
  });

  it("passes track data through and lets deck skip identical frames", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed" });
    const first = evaluateTimeline(stages, spec, 0.9);
    const props = buildDeckOverlayProps(first.visiblePaths, first.markerPosition);
    const layer = props.layers?.find((l) => (l as { id?: string }).id === "trip-route-paths") as unknown as {
      props: { data: unknown; dataComparator?: (a: unknown[], b: unknown[]) => boolean };
    };
    expect(layer.props.data).toBe(first.visiblePaths);
    const cmp = layer.props.dataComparator!;
    expect(cmp([...first.visiblePaths], first.visiblePaths)).toBe(true);
    expect(cmp(first.visiblePaths.slice(1), first.visiblePaths)).toBe(false);
    expect(cmp([{ ...first.visiblePaths[0]! }, ...first.visiblePaths.slice(1)], first.visiblePaths)).toBe(false);
  });
});

describe("progressive elevation curtain cache", () => {
  it("reuses completed stage curtains across partial frames", () => {
    const stages = makeStages();
    const first = buildElevationCurtainData(stages, 1.4, 4500);
    const second = buildElevationCurtainData(stages, 1.4, 4700);
    const idsA = (d: typeof first) => d.polygons.filter((p) => p.id.startsWith("a-"));
    expect(idsA(first).length).toBeGreaterThan(0);
    idsA(first).forEach((p, i) => expect(idsA(second)[i]).toBe(p));
    expect(first.ridges.find((r) => r.id === "a-ridge")).toBe(second.ridges.find((r) => r.id === "a-ridge"));
    expect(first.ridges.find((r) => r.id === "b-ridge")).not.toBe(second.ridges.find((r) => r.id === "b-ridge"));
  });

  it("equals the uncached computation", () => {
    const warm = makeStages();
    for (const max of [0, 500, 3899, 3900, 3901, 4500, 4600, 7800, 9000, 20000, 4500]) {
      expect(buildElevationCurtainData(warm, 1.4, max)).toEqual(
        buildElevationCurtainData(makeStages(), 1.4, max),
      );
    }
  });

  it("matches full curtain when the window covers every stage", () => {
    const stages = makeStages();
    expect(buildElevationCurtainData(stages, 1.4, 1e9)).toEqual(buildElevationCurtainData(stages, 1.4));
  });
});

type RouteLayerProbe = {
  id: string;
  props: { data: readonly unknown[]; dataComparator?: (a: unknown, b: unknown) => boolean };
};

function routeLayers(props: ReturnType<typeof buildDeckOverlayProps>): RouteLayerProbe[] {
  return (props.layers as unknown as RouteLayerProbe[]).filter((l) => l.id.startsWith("trip-route-"));
}

function buildSplitFrame(
  stabilizeDone: ReturnType<typeof createArrayStabilizer<VisiblePathSegment>>,
  stabilizeActive: ReturnType<typeof createArrayStabilizer<VisiblePathSegment>>,
  stages: TimelineStage[],
  spec: RenderSpecV2,
  progress: number,
) {
  const evaluated = evaluateTimeline(stages, spec, progress);
  return {
    evaluated,
    props: buildDeckOverlayProps(stabilizeActive(evaluated.activePaths), evaluated.markerPosition, {
      completedTracks: stabilizeDone(evaluated.completedPaths),
    }),
  };
}

describe("completed and active route layers", () => {
  it("keeps the completed layer data untouched while the playhead moves inside a later stage", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed", color_by: "stage" });
    const stabilizeDone = createArrayStabilizer<VisiblePathSegment>();
    const stabilizeActive = createArrayStabilizer<VisiblePathSegment>();
    const first = buildSplitFrame(stabilizeDone, stabilizeActive, stages, spec, 0.7);
    const second = buildSplitFrame(stabilizeDone, stabilizeActive, stages, spec, 0.75);

    const doneFirst = routeLayers(first.props).find((l) => l.id === "trip-route-paths-done")!;
    const doneSecond = routeLayers(second.props).find((l) => l.id === "trip-route-paths-done")!;
    expect(doneFirst.props.data.length).toBeGreaterThan(0);
    expect(doneSecond.props.data).toBe(doneFirst.props.data);
    expect(doneFirst.props.dataComparator!(doneSecond.props.data, doneFirst.props.data)).toBe(true);

    const casingFirst = routeLayers(first.props).find((l) => l.id === "trip-route-casing-done")!;
    const casingSecond = routeLayers(second.props).find((l) => l.id === "trip-route-casing-done")!;
    expect(casingSecond.props.data).toBe(casingFirst.props.data);

    const activeFirst = routeLayers(first.props).find((l) => l.id === "trip-route-paths")!;
    const activeSecond = routeLayers(second.props).find((l) => l.id === "trip-route-paths")!;
    expect(activeSecond.props.data).not.toBe(activeFirst.props.data);
    expect((activeSecond.props.data as VisiblePathSegment[]).every((s) => s.stageId === "c")).toBe(true);
  });

  it("changes the completed data only when a stage becomes fully covered", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed", color_by: "stage" });
    const stabilizeDone = createArrayStabilizer<VisiblePathSegment>();
    const stabilizeActive = createArrayStabilizer<VisiblePathSegment>();
    const inB = buildSplitFrame(stabilizeDone, stabilizeActive, stages, spec, 0.45);
    const inC = buildSplitFrame(stabilizeDone, stabilizeActive, stages, spec, 0.7);
    expect(inB.evaluated.completedPaths.every((s) => s.stageId === "a")).toBe(true);
    expect(new Set(inC.evaluated.completedPaths.map((s) => s.stageId))).toEqual(new Set(["a", "b"]));
    expect(inC.evaluated.completedPaths).not.toBe(inB.evaluated.completedPaths);
  });

  it("draws casings below paths and keeps the old stacking order", () => {
    const stages = makeStages();
    const spec = specWith({ visibility_mode: "traversed" });
    const { props } = buildSplitFrame(
      createArrayStabilizer<VisiblePathSegment>(),
      createArrayStabilizer<VisiblePathSegment>(),
      stages,
      spec,
      0.7,
    );
    expect(routeLayers(props).map((l) => l.id)).toEqual([
      "trip-route-casing-done",
      "trip-route-casing",
      "trip-route-paths-done",
      "trip-route-paths",
    ]);
  });

  it.each(["traversed", "full", "trail"] as const)(
    "concatenates to the visible paths in %s mode",
    (mode) => {
      const stages = makeStages();
      for (const colorBy of ["stage", "grade"] as const) {
        const spec = specWith({
          visibility_mode: mode,
          color_by: colorBy,
          trail_duration_seconds: 2,
          duration_seconds: 10,
        });
        for (const progress of [0, 0.2, 0.45, 0.7, 0.99, 1]) {
          const evaluated = evaluateTimeline(stages, spec, progress);
          expect([...evaluated.completedPaths, ...evaluated.activePaths]).toEqual(evaluated.visiblePaths);
          evaluated.completedPaths.forEach((s, i) => expect(evaluated.visiblePaths[i]).toBe(s));
        }
      }
    },
  );

  it("treats every path as active when no completed tracks are given", () => {
    const stages = makeStages();
    const evaluated = evaluateTimeline(stages, specWith({ visibility_mode: "traversed" }), 0.7);
    const props = buildDeckOverlayProps(evaluated.visiblePaths, evaluated.markerPosition);
    const layers = routeLayers(props);
    expect(layers.find((l) => l.id === "trip-route-paths-done")!.props.data).toEqual([]);
    expect(layers.find((l) => l.id === "trip-route-paths")!.props.data).toBe(evaluated.visiblePaths);
  });
});

describe("completed segment cache bound", () => {
  it("evicts the oldest colour key instead of growing without limit", () => {
    const stages = makeStages();
    const frame = (i: number) =>
      evaluateTimeline(
        stages,
        specWith({
          visibility_mode: "traversed",
          stage_colors: { a: `#${(0x100000 + i * 0x101).toString(16)}` },
        }),
        0.9,
      ).completedPaths.find((s) => s.stageId === "a")!;
    const first = frame(0);
    expect(frame(0)).toBe(first);
    const latest = frame(20);
    for (let i = 1; i < 20; i++) frame(i);
    expect(frame(0)).not.toBe(first);
    expect(frame(19)).toBe(frame(19));
    expect(latest.color).not.toEqual(first.color);
  });
});

describe("progressive elevation curtain layers", () => {
  it("hands back the same completed arrays while the playhead stays inside a later stage", () => {
    const stages = makeStages();
    const first = buildElevationCurtainLayers(stages, 1.4, 4500);
    const second = buildElevationCurtainLayers(stages, 1.4, 4700);
    expect(first.completed.polygons.length).toBeGreaterThan(0);
    expect(second.completed.polygons).toBe(first.completed.polygons);
    expect(second.completed.ridges).toBe(first.completed.ridges);
    expect(first.completed.ridges.map((r) => r.id)).toEqual(["a-ridge"]);
    expect(second.active.polygons).not.toBe(first.active.polygons);
    expect(second.active.ridges.map((r) => r.id)).toEqual(["b-ridge"]);
  });

  it("only changes the completed arrays when another stage completes", () => {
    const stages = makeStages();
    const inB = buildElevationCurtainLayers(stages, 1.4, 4500);
    const inC = buildElevationCurtainLayers(stages, 1.4, 8000);
    expect(inC.completed.ridges.map((r) => r.id)).toEqual(["a-ridge", "b-ridge"]);
    expect(inC.completed.polygons).not.toBe(inB.completed.polygons);
    expect(buildElevationCurtainLayers(stages, 2, 8000).completed.polygons).not.toBe(inC.completed.polygons);
  });

  it("concatenates to the combined curtain", () => {
    const stages = makeStages();
    for (const max of [0, 3899, 3901, 4500, 7800, 9000, 20000]) {
      const layers = buildElevationCurtainLayers(stages, 1.4, max);
      const combined = buildElevationCurtainData(makeStages(), 1.4, max);
      expect([...layers.completed.polygons, ...layers.active.polygons]).toEqual(combined.polygons);
      expect([...layers.completed.ridges, ...layers.active.ridges]).toEqual(combined.ridges);
    }
  });

  it("keeps completed curtain data stable through the deck layers", () => {
    const stages = makeStages();
    const frame = (maxDistanceM: number) =>
      buildDeckOverlayProps([], [0, 0], {
        elevationCurtain: true,
        elevationStages: stages,
        terrainExaggeration: 1.4,
        maxDistanceM,
      });
    const find = (props: ReturnType<typeof buildDeckOverlayProps>, id: string) =>
      (props.layers as unknown as { id: string; props: { data: unknown } }[]).find((l) => l.id === id);
    const one = frame(4500);
    const two = frame(4700);
    expect(find(two, "trip-elevation-curtain-done")!.props.data).toBe(find(one, "trip-elevation-curtain-done")!.props.data);
    expect(find(two, "trip-elevation-ridge-done")!.props.data).toBe(find(one, "trip-elevation-ridge-done")!.props.data);
    const ids = (one.layers as unknown as { id: string }[]).map((l) => l.id).filter((id) => id.startsWith("trip-elevation-"));
    expect(ids).toEqual([
      "trip-elevation-curtain-done",
      "trip-elevation-curtain",
      "trip-elevation-ridge-done",
      "trip-elevation-ridge",
    ]);
  });

  it("never treats a stage with a non-finite distance as complete", () => {
    const stages = makeStages();
    stages[0]!.points[5]!.globalDistM = Number.NaN;
    const expected = buildElevationCurtainData(withoutPoint(5), 1.4);
    const aRidgePath = (data: { ridges: { id: string; path: unknown }[] }) =>
      data.ridges.find((r) => r.id === "a-ridge")!.path;
    for (const max of [1e9, 4500]) {
      const layers = buildElevationCurtainLayers(stages, 1.4, max);
      expect(layers.completed.polygons.filter((p) => p.id.startsWith("a-"))).toEqual([]);
      expect(aRidgePath({ ridges: [...layers.completed.ridges, ...layers.active.ridges] })).toEqual(
        aRidgePath(expected),
      );
    }
  });
});

describe("curtain completeness with non-finite distances", () => {
  it("applies the distance filter to a stage with a NaN distance", () => {
    const stages = makeStages();
    stages[0]!.points[5]!.globalDistM = Number.NaN;
    const aRidge = (data: ReturnType<typeof buildElevationCurtainData>) =>
      data.ridges.find((r) => r.id === "a-ridge")!.path;
    expect(aRidge(buildElevationCurtainData(stages, 1.4, 1e9))).toEqual(
      aRidge(buildElevationCurtainData(withoutPoint(5), 1.4)),
    );
  });
});
