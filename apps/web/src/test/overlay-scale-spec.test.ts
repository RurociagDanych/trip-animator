import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, normalizeRenderSpecV2 } from "../lib/api/types";

const FIELDS = ["elevation_chart_scale", "chapter_card_scale"] as const;

describe.each(FIELDS)("%s normalization", (field) => {
  it("defaults to 1 on a new spec", () => {
    expect(createDefaultRenderSpecV2()[field]).toBe(1);
  });

  it("defaults to 1 when a stored spec predates the field", () => {
    expect(normalizeRenderSpecV2({ elevation_chart_overlay: true })[field]).toBe(1);
  });

  it("keeps values inside the bounds", () => {
    expect(normalizeRenderSpecV2({ [field]: 1.7 })[field]).toBe(1.7);
  });

  it("clamps values outside 0.5 to 2", () => {
    expect(normalizeRenderSpecV2({ [field]: 0.1 })[field]).toBe(0.5);
    expect(normalizeRenderSpecV2({ [field]: 9 })[field]).toBe(2);
  });

  it("falls back to 1 for non-numeric and non-finite values", () => {
    for (const bad of ["big", null, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(normalizeRenderSpecV2({ [field]: bad } as never)[field]).toBe(1);
    }
  });
});
