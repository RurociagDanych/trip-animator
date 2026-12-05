import { describe, expect, it } from "vitest";
import { createDefaultRenderSpecV2, normalizeRenderSpecV2 } from "../lib/api/types";

const FIELDS = ["chapter_card_scale"] as const;

describe.each(FIELDS)("%s normalization", (field) => {
  it("defaults to 1 on a new spec", () => {
    expect(createDefaultRenderSpecV2()[field]).toBe(1);
  });

  it("defaults to 1 when a stored spec predates the field", () => {
    expect(normalizeRenderSpecV2({ show_chapter_cards: true })[field]).toBe(1);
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

describe("chapter_card_position normalization", () => {
  it("defaults to bottom on a new spec and on a stored spec without the field", () => {
    expect(createDefaultRenderSpecV2().chapter_card_position).toBe("bottom");
    expect(normalizeRenderSpecV2({ show_chapter_cards: true }).chapter_card_position).toBe("bottom");
  });

  it("keeps top and bottom", () => {
    expect(normalizeRenderSpecV2({ chapter_card_position: "top" }).chapter_card_position).toBe("top");
    expect(normalizeRenderSpecV2({ chapter_card_position: "bottom" }).chapter_card_position).toBe("bottom");
  });

  it("falls back to bottom for any other value", () => {
    for (const bad of ["auto", "left", "", null, 3]) {
      expect(normalizeRenderSpecV2({ chapter_card_position: bad } as never).chapter_card_position).toBe("bottom");
    }
  });
});

describe("climb_callout_scale normalization", () => {
  it("defaults to 1 on a new spec and on a stored spec without the field", () => {
    expect(createDefaultRenderSpecV2().climb_callout_scale).toBe(1);
    expect(normalizeRenderSpecV2({ show_climb_callouts: true }).climb_callout_scale).toBe(1);
  });

  it("keeps values inside 0.75 to 2.0 and clamps out-of-range values", () => {
    expect(normalizeRenderSpecV2({ climb_callout_scale: 1.45 }).climb_callout_scale).toBe(1.45);
    expect(normalizeRenderSpecV2({ climb_callout_scale: 0.2 }).climb_callout_scale).toBe(0.75);
    expect(normalizeRenderSpecV2({ climb_callout_scale: 5.0 }).climb_callout_scale).toBe(2.0);
  });

  it("falls back to 1 for non-numeric and non-finite values", () => {
    for (const bad of ["big", null, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(normalizeRenderSpecV2({ climb_callout_scale: bad } as never).climb_callout_scale).toBe(1);
    }
  });
});

describe("photo_card_scale normalization", () => {
  it("defaults to 1 on a new spec and on a stored spec without the field", () => {
    expect(createDefaultRenderSpecV2().photo_card_scale).toBe(1);
    expect(normalizeRenderSpecV2({ show_photos: true }).photo_card_scale).toBe(1);
  });

  it("keeps values inside 0.75 to 1.75 and clamps out-of-range values", () => {
    expect(normalizeRenderSpecV2({ photo_card_scale: 1.35 }).photo_card_scale).toBe(1.35);
    expect(normalizeRenderSpecV2({ photo_card_scale: 0.2 }).photo_card_scale).toBe(0.75);
    expect(normalizeRenderSpecV2({ photo_card_scale: 3.0 }).photo_card_scale).toBe(1.75);
  });

  it("falls back to 1 for non-numeric and non-finite values", () => {
    for (const bad of ["big", null, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      expect(normalizeRenderSpecV2({ photo_card_scale: bad } as never).photo_card_scale).toBe(1);
    }
  });
});

describe("photo_card_position normalization", () => {
  it("defaults to auto on a new spec and on a stored spec without the field", () => {
    expect(createDefaultRenderSpecV2().photo_card_position).toBe("auto");
    expect(normalizeRenderSpecV2({ show_photos: true }).photo_card_position).toBe("auto");
  });

  it("keeps all valid positions", () => {
    for (const pos of [
      "auto",
      "top-left",
      "top-center",
      "top-right",
      "bottom-left",
      "bottom-center",
      "bottom-right",
    ] as const) {
      expect(normalizeRenderSpecV2({ photo_card_position: pos }).photo_card_position).toBe(pos);
    }
  });

  it("falls back to auto for unknown values", () => {
    for (const bad of ["center", "top", "", null, 1, "TOP-LEFT"]) {
      expect(normalizeRenderSpecV2({ photo_card_position: bad } as never).photo_card_position).toBe("auto");
    }
  });
});
