import { describe, expect, it } from "vitest";
import {
  CLIMB_CALLOUT_MAX_W,
  DOM_PIN_LABEL_METRICS,
  PIN_LABEL_RISE_PX,
  normalizeSummitName,
  truncateToCodePoints,
  truncateToGraphemes,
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


  it("drops a pin label that touches an obstacle rectangle and keeps the dot only", () => {
    const pins = [{ id: "a", category: "Cat 2" as const, x: 200, y: 100, label: "Passo Fictional" }];
    const top = 100 - PIN_LABEL_RISE_PX;
    const hit = { x: 190, y: top, width: 40, height: 10 };
    const miss = { x: 190, y: top - 60, width: 40, height: 10 };
    expect([...resolveClimbPinLabels(pins, DOM_PIN_LABEL_METRICS, [hit])]).toEqual([]);
    expect([...resolveClimbPinLabels(pins, DOM_PIN_LABEL_METRICS, [miss])]).toEqual(["a"]);
  });

  it("lets an obstacle owned by the same climb through", () => {
    const pins = [{ id: "a", category: "Cat 2" as const, x: 200, y: 100, label: "Passo Fictional" }];
    const own = { ownerId: "a", x: 190, y: 100 - PIN_LABEL_RISE_PX, width: 40, height: 10 };
    expect([...resolveClimbPinLabels(pins, DOM_PIN_LABEL_METRICS, [own])]).toEqual(["a"]);
    expect([...resolveClimbPinLabels(pins, DOM_PIN_LABEL_METRICS, [{ ...own, ownerId: "b" }])]).toEqual([]);
  });

  it("measures DOM pin labels at 6.5 px per character and 12 px high", () => {
    expect(DOM_PIN_LABEL_METRICS.charPx).toBe(6.5);
    expect(DOM_PIN_LABEL_METRICS.height).toBe(12);
  });
});

describe("summit names that are not NFC", () => {
  const nfd = (s: string) => s.normalize("NFD");
  const cases = [
    ["Polish", "Przełęcz pod Śnieżnikiem"],
    ["Czech", "Sněžka a Sněžné jámy hřeben"],
    ["Hungarian", "Kékes-tető és Galyatető hegygerinc"],
  ] as const;

  for (const [language, name] of cases) {
    it(`cuts ${language} NFD names to 18 visible characters without losing accents`, () => {
      const cut = truncatePinLabel(normalizeSummitName(nfd(name))!);
      expect(cut).toBe(truncatePinLabel(name));
      expect(cut.endsWith("\u2026")).toBe(true);
      expect([...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(cut)]).toHaveLength(18);
      expect(cut.normalize("NFC")).toBe(cut);
    });
  }

  it("never leaves a space before the ellipsis", () => {
    expect(truncatePinLabel("Abcdefghijklmnop qrstuvwxyz")).toBe("Abcdefghijklmnop\u2026");
  });

  it("normalises to NFC, trims, and returns null for blank or missing names", () => {
    expect(normalizeSummitName(nfd("Śnieżnik  "))).toBe("Śnieżnik");
    expect(normalizeSummitName("   ")).toBeNull();
    expect(normalizeSummitName(null)).toBeNull();
    expect(normalizeSummitName(undefined)).toBeNull();
  });

  it("truncates by grapheme without splitting a surrogate pair or a combining sequence", () => {
    const emoji = "\u{1F3D4}".repeat(5);
    expect(truncateToGraphemes(emoji, 3)).toBe("\u{1F3D4}".repeat(3));
    expect(truncateToGraphemes(nfd("ęęęę"), 2)).toBe(nfd("ęę"));
    expect(truncateToGraphemes("short", 64)).toBe("short");
  });

  it("caps a label by code points at a grapheme boundary", () => {
    const family = "\u{1F468}\u200D\u{1F469}\u200D\u{1F467}\u200D\u{1F466}";
    const capped = truncateToCodePoints(family.repeat(10), 64);
    expect([...capped].length).toBeLessThanOrEqual(64);
    expect(capped).toBe(family.repeat(9));
    const devanagari = "\u0915\u094D\u0937\u093F".repeat(20);
    const cut = truncateToCodePoints(devanagari, 64);
    expect([...cut].length).toBe(64);
    expect(cut).toBe("\u0915\u094D\u0937\u093F".repeat(16));
    expect(truncateToCodePoints("short", 64)).toBe("short");
  });
});
