import { describe, expect, it } from "vitest";
import { MAX_FRAME_DT_MS, clampFrameDelta } from "../lib/playback-clock";

describe("clampFrameDelta", () => {
  it("passes normal frame deltas through", () => {
    expect(clampFrameDelta(16.7)).toBe(16.7);
    expect(clampFrameDelta(MAX_FRAME_DT_MS)).toBe(MAX_FRAME_DT_MS);
  });

  it("caps a hidden-tab gap at the clamp", () => {
    expect(clampFrameDelta(90_000)).toBe(MAX_FRAME_DT_MS);
  });

  it("never returns a negative or non-finite delta", () => {
    expect(clampFrameDelta(-5)).toBe(0);
    expect(clampFrameDelta(Number.NaN)).toBe(0);
    expect(clampFrameDelta(Number.POSITIVE_INFINITY)).toBe(MAX_FRAME_DT_MS);
  });
});
