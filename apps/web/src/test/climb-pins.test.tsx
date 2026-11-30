import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TripStageCanvas } from "../components/stage/TripStageCanvas";
import {
  createDefaultRenderSpecV2,
  type ClimbCategory,
  type ClimbHighlightOut,
} from "../lib/api/types";
import type { TimelinePoint, TimelineStage } from "../lib/geo/timeline";

function makePoint(lon: number, lat: number, cumDistM: number, elapsedS: number): TimelinePoint {
  return {
    lat,
    lon,
    lonUnwrapped: lon,
    elevM: 1200 + cumDistM * 0.04,
    cumDistM,
    globalDistM: cumDistM,
    speedMps: 5,
    gradePct: 4,
    elapsedS,
    globalElapsedS: elapsedS,
    tsUtcMs: 1_750_000_000_000 + elapsedS * 1000,
    segmentIdx: 0,
  };
}

const stage: TimelineStage = {
  id: "stage-pins",
  name: "Fictional Pin Stage",
  dayIndex: 1,
  stageOrder: 0,
  activityType: "cycling",
  color: "#38bdf8",
  transition: "none",
  distanceM: 20_000,
  elevationGainM: 800,
  movingSeconds: 3600,
  elapsedSeconds: 3600,
  hasTimestamps: true,
  points: [
    makePoint(0.45, 0.22, 0, 0),
    makePoint(0.55, 0.25, 10_000, 1800),
    makePoint(0.65, 0.28, 20_000, 3600),
  ],
};

function climb(
  id: string,
  summitName: string | null | undefined,
  category: ClimbCategory,
  summitProgress: number,
  lon: number,
  lat: number,
): ClimbHighlightOut {
  return {
    id,
    stage_id: stage.id,
    name: `Generated ${id}`,
    summit_name: summitName,
    category,
    start_dist_m: 1000,
    end_dist_m: 2000,
    start_progress: summitProgress - 0.05,
    end_progress: summitProgress,
    summit_progress: summitProgress,
    summit_lat: lat,
    summit_lon: lon,
    summit_elev_m: 1560,
    distance_m: 1000,
    elevation_gain_m: 100,
    avg_grade_pct: 6,
    max_grade_pct: 9,
    fiets_score: 5,
  };
}

function renderAt(progressRatio: number, climbs: ClimbHighlightOut[]) {
  const spec = createDefaultRenderSpecV2();
  spec.camera_mode = "follow-marker";
  spec.show_climb_callouts = true;
  spec.climb_callout_duration_s = 4;
  return render(
    <TripStageCanvas
      stages={[stage]}
      spec={spec}
      progressRatio={progressRatio}
      durationS={20}
      travelDurationS={20}
      climbs={climbs}
      renderMode="deterministic"
      exactSize={{ width: 1280, height: 720 }}
    />,
  );
}

describe("SVG fallback climb pins show summit names", () => {
  it("draws no pin for an unnamed climb", () => {
    renderAt(0.95, [
      climb("unnamed-null", null, "HC", 0.9, 0.62, 0.27),
      climb("unnamed-missing", undefined, "Cat 1", 0.92, 0.6, 0.265),
      climb("blank", "  ", "Cat 2", 0.93, 0.58, 0.26),
    ]);
    expect(screen.queryByTestId("svg-climb-pin-unnamed-null")).not.toBeInTheDocument();
    expect(screen.queryByTestId("svg-climb-pin-unnamed-missing")).not.toBeInTheDocument();
    expect(screen.queryByTestId("svg-climb-pin-blank")).not.toBeInTheDocument();
  });

  it("labels a pin with the summit name cut to 18 characters", () => {
    renderAt(1, [climb("early", "Passo di Giau e Falzarego", "Cat 2", 0.3, 0.52, 0.24)]);
    const pin = screen.getByTestId("svg-climb-pin-early");
    expect(within(pin).getByText("Passo di Giau e F\u2026")).toBeInTheDocument();
  });

  it("shows the pin label right after the summit in follow-marker mode because no callout is drawn without WebGL", () => {
    renderAt(0.31, [climb("early", "Passo di Giau e Falzarego", "Cat 2", 0.3, 0.52, 0.24)]);
    expect(screen.queryByTestId("climb-callout-early")).not.toBeInTheDocument();
    expect(
      within(screen.getByTestId("svg-climb-pin-early")).getByText("Passo di Giau e F\u2026"),
    ).toBeInTheDocument();
  });

  it("keeps the label of the harder climb when two pin labels overlap and leaves only the dot on the other", () => {
    renderAt(1, [
      climb("easy", "Passo Fictional Uno", "Cat 3", 0.3, 0.52, 0.24),
      climb("hard", "Passo Fictional Due", "Cat 1", 0.35, 0.5201, 0.2401),
      climb("far", "Colle Distante", "Cat 4", 0.4, 0.63, 0.275),
    ]);
    expect(screen.getByTestId("svg-climb-pin-easy").querySelector("circle")).not.toBeNull();
    expect(screen.getByTestId("svg-climb-pin-easy").querySelector("text")).toBeNull();
    expect(screen.getByTestId("svg-climb-pin-hard").querySelector("text")).not.toBeNull();
    expect(screen.getByTestId("svg-climb-pin-far").querySelector("text")).not.toBeNull();
  });
});
