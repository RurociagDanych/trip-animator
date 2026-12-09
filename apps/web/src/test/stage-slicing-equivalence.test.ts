import { describe, expect, it } from "vitest";
import { buildElevationCurtainData, buildElevationCurtainLayers } from "../lib/geo/map-config";
import {
  sliceStageColorByPaths,
  sliceStageColorByPathsLinear,
  sliceStagePath,
  sliceStagePathLinear,
  type TimelinePoint,
  type TimelineStage,
} from "../lib/geo/timeline";

function makeRandom(seed: number) {
  let state = seed;
  return () => ((state = (state * 1664525 + 1013904223) >>> 0) / 2 ** 32);
}

type Elevation = "all" | "some" | "none";

function randomStage(rnd: () => number, count: number, elevation: Elevation): TimelineStage {
  let dist = Math.floor(rnd() * 3) * 100;
  let time = Math.floor(rnd() * 3) * 10;
  let segmentIdx = 0;
  const points: TimelinePoint[] = [];
  for (let i = 0; i < count; i++) {
    // Zero increments are allowed so equal metrics occur.
    if (rnd() < 0.5) dist += Math.floor(rnd() * 3) * 50;
    if (rnd() < 0.5) time += Math.floor(rnd() * 3) * 5;
    if (rnd() < 0.1) segmentIdx++;
    const elevM =
      elevation === "all" ? 100 + rnd() * 500 : elevation === "none" ? null : rnd() < 0.5 ? null : 100 + rnd() * 500;
    points.push({
      lat: i * 0.001,
      lon: i * 0.001,
      lonUnwrapped: i * 0.001,
      elevM,
      cumDistM: dist,
      globalDistM: dist,
      speedMps: rnd() * 10,
      gradePct: (rnd() - 0.5) * 20,
      hrBpm: 100,
      watts: 100 + rnd() * 300,
      elapsedS: time,
      globalElapsedS: time,
      tsUtcMs: null,
      segmentIdx,
    });
  }
  return {
    id: `s${Math.floor(rnd() * 1e6)}`,
    name: "x",
    dayIndex: 1,
    stageOrder: 0,
    activityType: "ride",
    color: "#38bdf8",
    transition: "none",
    distanceM: dist,
    elevationGainM: 0,
    movingSeconds: 0,
    elapsedSeconds: 0,
    hasTimestamps: true,
    points,
  } as unknown as TimelineStage;
}

describe("randomized slicing equivalence", () => {
  it("matches the linear slicers for random stages and windows", () => {
    const rnd = makeRandom(12345);
    for (let k = 0; k < 150; k++) {
      const stage = randomStage(rnd, 1 + Math.floor(rnd() * 30), "all");
      const last = stage.points[stage.points.length - 1]!;
      for (const time of [false, true]) {
        const hi = time ? last.globalElapsedS : last.globalDistM;
        const metricOf = (p: TimelinePoint) => (time ? p.globalElapsedS : p.globalDistM);
        const pick = () =>
          rnd() < 0.4
            ? metricOf(stage.points[Math.floor(rnd() * stage.points.length)]!)
            : -20 + rnd() * (hi + 40);
        for (let q = 0; q < 6; q++) {
          let a = pick();
          let b = pick();
          if (rnd() < 0.8 && a > b) [a, b] = [b, a];
          expect(sliceStagePath(stage, a, b, time)).toEqual(sliceStagePathLinear(stage, a, b, time));
          for (const mode of ["speed", "grade", "hr", "watts"] as const) {
            expect(sliceStageColorByPaths(stage, a, b, time, mode, [1, 2, 3])).toEqual(
              sliceStageColorByPathsLinear(stage, a, b, time, mode, [1, 2, 3]),
            );
          }
        }
      }
    }
  });
});

describe("randomized curtain equivalence", () => {
  it("keeps the split curtain equal to the combined one for random stages and limits", () => {
    const rnd = makeRandom(777);
    const elevations: Elevation[] = ["all", "some", "none"];
    for (let k = 0; k < 40; k++) {
      const stages = [0, 1, 2].map(() =>
        randomStage(rnd, 1 + Math.floor(rnd() * 40), elevations[Math.floor(rnd() * 3)]!),
      );
      let offset = 0;
      for (const stage of stages) {
        for (const p of stage.points) p.globalDistM += offset;
        offset = stage.points[stage.points.length - 1]!.globalDistM + 10;
      }
      for (let q = 0; q < 6; q++) {
        const exaggeration = [1, 1.4, 2][Math.floor(rnd() * 3)]!;
        const limit =
          rnd() < 0.2
            ? stages[Math.floor(rnd() * 3)]!.points[0]!.globalDistM + (rnd() < 0.5 ? 0 : 1)
            : rnd() * offset;
        const combined = buildElevationCurtainData(stages, exaggeration, limit);
        const layers = buildElevationCurtainLayers(stages, exaggeration, limit);
        expect([...layers.completed.polygons, ...layers.active.polygons]).toEqual(combined.polygons);
        expect([...layers.completed.ridges, ...layers.active.ridges]).toEqual(combined.ridges);
        expect(buildElevationCurtainData(stages, exaggeration, limit)).toEqual(combined);
      }
    }
  });
});
