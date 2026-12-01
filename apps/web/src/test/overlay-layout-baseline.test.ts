import { describe, expect, it } from "vitest";
import baseline from "./fixtures/overlay-layout-baseline.json";
import { landscapeScenarios, scenarioKey, solveScenario, solvedRects } from "./overlay-layout-scenarios";

describe("overlay layout at scale 1.0 in landscape", () => {
  it("covers every scenario recorded before the scale option existed", () => {
    expect(Object.keys(baseline)).toHaveLength(landscapeScenarios().length);
  });

  it.each(landscapeScenarios().map((scenario) => [scenarioKey(scenario), scenario] as const))(
    "keeps the rects of the solver before the scale option: %s",
    (key, scenario) => {
      const recorded = (baseline as Record<string, unknown>)[key];
      expect(solvedRects(solveScenario(scenario))).toEqual(recorded);
    },
  );
});
