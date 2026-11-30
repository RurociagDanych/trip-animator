import { describe, expect, it } from "vitest";
import {
  CLIMB_CALLOUT_MAX_W,
  CLIMB_CALLOUT_MIN_W,
  estimateClimbCalloutWidth,
  resolveClimbPinLabels,
  truncatePinLabel,
} from "../lib/geo/climb-names";

describe("climb summit name helpers", () => {
  it("cuts pin labels to 18 characters with an ellipsis and keeps shorter names", () => {
    expect(truncatePinLabel("Stelvio")).toBe("Stelvio");
    expect(truncatePinLabel("A".repeat(18))).toBe("A".repeat(18));
    const cut = truncatePinLabel("Passo di Giau e Falzarego");
    expect(cut.length).toBe(18);
    expect(cut.endsWith("\u2026")).toBe(true);
  });

  it("sizes the callout from 136 to 200 px following the name", () => {
    expect(estimateClimbCalloutWidth("Alp", "1,200 m")).toBe(CLIMB_CALLOUT_MIN_W);
    const mid = estimateClimbCalloutWidth("Passo di Giau", "2,236 m");
    expect(mid).toBeGreaterThan(CLIMB_CALLOUT_MIN_W);
    expect(mid).toBeLessThan(CLIMB_CALLOUT_MAX_W);
    expect(estimateClimbCalloutWidth("X".repeat(80), "2,236 m")).toBe(CLIMB_CALLOUT_MAX_W);
    expect(estimateClimbCalloutWidth("Passo di Giau e Falzarego", "2,236 m")).toBeGreaterThanOrEqual(
      estimateClimbCalloutWidth("Passo di Giau", "2,236 m"),
    );
  });

  it("keeps the label of the harder climb when two pin labels overlap and ties go to the earlier climb", () => {
    const pin = (id: string, category: "HC" | "Cat 1" | "Cat 2" | "Cat 3" | "Cat 4", x: number) => ({
      id,
      category,
      x,
      y: 100,
      label: "Passo Fictional",
    });
    expect([...resolveClimbPinLabels([pin("a", "Cat 2", 100), pin("b", "HC", 110)])]).toEqual(["b"]);
    expect([...resolveClimbPinLabels([pin("a", "Cat 3", 100), pin("b", "Cat 3", 110)])]).toEqual(["a"]);
    expect([...resolveClimbPinLabels([pin("a", "Cat 4", 100), pin("b", "Cat 1", 300)])].sort()).toEqual([
      "a",
      "b",
    ]);
  });

  it("does not let a hidden pin label take space from a neighbour", () => {
    const pins = [
      { id: "hard", category: "HC" as const, x: 100, y: 100, label: "Passo Fictional" },
      { id: "easy", category: "Cat 4" as const, x: 110, y: 100, label: "Passo Fictional" },
    ];
    expect([...resolveClimbPinLabels(pins, new Set(["hard"]))]).toEqual(["easy"]);
  });
});
