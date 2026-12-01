import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, type ClimbHighlightOut } from "../lib/api/types";
import {
  generateClimbSpotlightKeyframes,
  generateExpeditionDocKeyframes,
} from "../lib/geo/director";
import { mapClimbsToTimelineProgress, type TimelineStage } from "../lib/geo/timeline";

const stage: TimelineStage = {
  id: "stage-1",
  name: "Mountain Stage",
  dayIndex: 1,
  stageOrder: 0,
  activityType: "cycling",
  color: "#38bdf8",
  transition: "none",
  distanceM: 10000,
  elevationGainM: 800,
  movingSeconds: 2400,
  elapsedSeconds: 2400,
  hasTimestamps: true,
  points: [0, 1].map((i) => ({
    lat: 45 + i * 0.05,
    lon: 10 + i * 0.05,
    lonUnwrapped: 10 + i * 0.05,
    elevM: 500 + i * 800,
    cumDistM: i * 10000,
    globalDistM: i * 10000,
    speedMps: 5,
    gradePct: 5,
    hrBpm: null,
    watts: null,
    elapsedS: i * 2400,
    globalElapsedS: i * 2400,
    tsUtcMs: i * 2400000,
    segmentIdx: 0,
  })),
};

function climb(id: string, summitName: string | null, fiets: number): ClimbHighlightOut {
  return {
    id,
    stage_id: "stage-1",
    name: `Climb 3 (1234m) ${id}`,
    summit_name: summitName,
    category: "HC",
    start_dist_m: 2000,
    end_dist_m: 4000,
    start_progress: 0.2,
    end_progress: 0.4,
    summit_progress: 0.4,
    summit_lat: 45.02,
    summit_lon: 10.02,
    summit_elev_m: 1300,
    distance_m: 2000,
    elevation_gain_m: 600,
    avg_grade_pct: 10,
    max_grade_pct: 14,
    fiets_score: fiets,
  };
}

describe("Expedition Doc keyframe label at the top climb", () => {
  const spec = createDefaultRenderSpecV2();

  it("is the bare summit name of the top climb", () => {
    const keyframes = generateExpeditionDocKeyframes({
      stages: [stage],
      spec,
      climbs: [climb("low", "Colle Basso", 3), climb("top", "Stelvio", 9)],
    });
    expect(keyframes.map((kf) => kf.label)).toContain("Stelvio");
    expect(keyframes.some((kf) => /Orbit|Climb 3|Colle Basso/.test(kf.label))).toBe(false);
  });

  it("is empty for an unnamed top climb and keeps the keyframe", () => {
    const named = generateExpeditionDocKeyframes({
      stages: [stage],
      spec,
      climbs: [climb("top", "Stelvio", 9)],
    });
    const unnamed = generateExpeditionDocKeyframes({
      stages: [stage],
      spec,
      climbs: [climb("top", null, 9)],
    });
    expect(unnamed.map((kf) => kf.progress)).toEqual(named.map((kf) => kf.progress));
    expect(unnamed.some((kf) => /Orbit|Climb 3/.test(kf.label))).toBe(false);
    expect(unnamed.filter((kf) => kf.label === "")).toHaveLength(1);
  });
});

describe("summit names entering the film pipeline", () => {
  const spec = createDefaultRenderSpecV2();

  it("normalises summit names to NFC when mapping climbs to timeline progress", () => {
    const nfd = "Przełęcz pod Śnieżnikiem".normalize("NFD");
    const [mapped] = mapClimbsToTimelineProgress([climb("c", `  ${nfd} `, 5)], [stage], spec);
    expect(mapped?.summitName).toBe("Przełęcz pod Śnieżnikiem");
    expect(mapped?.summitName?.normalize("NFC")).toBe(mapped?.summitName);
  });

  it("cuts spotlight keyframe labels at 64 characters without splitting an emoji", () => {
    const name = "\u{1F3D4}".repeat(70);
    const keyframes = generateClimbSpotlightKeyframes({
      stages: [stage],
      spec,
      climbs: [climb("c", name, 5)],
    });
    const labels = keyframes.map((kf) => kf.label).filter((label) => label.includes("\u{1F3D4}"));
    expect(labels).toHaveLength(2);
    for (const label of labels) {
      expect(label).toBe("\u{1F3D4}".repeat(64));
    }
  });
});
