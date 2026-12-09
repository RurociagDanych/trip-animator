import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createPlayheadStore,
  type PlayheadStore,
  useSharePlaybackLoop,
} from "../components/share/share-playback";
import { MAX_FRAME_DT_MS } from "../lib/playback-clock";
import { type FakeRaf, installFakeRaf } from "./fake-raf";

const DURATION_S = 60;

describe("useSharePlaybackLoop", () => {
  let raf: FakeRaf;
  let store: PlayheadStore;

  beforeEach(() => {
    raf = installFakeRaf();
    store = createPlayheadStore();
  });

  afterEach(() => {
    cleanup();
    raf.restore();
  });

  function mount(isPlaying: boolean, onEnd: () => void, speed = 1) {
    return renderHook(
      (props: { playing: boolean }) =>
        useSharePlaybackLoop({
          store,
          isPlaying: props.playing,
          playbackSpeed: speed as 1,
          durationS: DURATION_S,
          onEnd,
        }),
      { initialProps: { playing: isPlaying } },
    );
  }

  it("advances the store by dt * speed / duration", () => {
    mount(true, () => {}, 2);
    act(() => raf.step(50));
    expect(store.getRatio()).toBeCloseTo((50 * 2) / (DURATION_S * 1000), 6);
  });

  it("advances by at most the clamp after a long background gap", () => {
    mount(true, () => {});
    act(() => raf.step(16));
    const before = store.getRatio();
    act(() => raf.step(300_000));
    expect(store.getRatio() - before).toBeCloseTo(MAX_FRAME_DT_MS / (DURATION_S * 1000), 6);
    expect(store.getRatio()).toBeLessThan(0.01);
  });

  it("stops once at the end and calls onEnd outside of any state update", () => {
    const onEnd = vi.fn();
    store.setRatio(0.999);
    mount(true, onEnd);
    act(() => raf.step(100));
    expect(store.getRatio()).toBe(1);
    expect(onEnd).toHaveBeenCalledTimes(1);
    expect(raf.pending()).toBe(0);
    act(() => raf.step(100));
    expect(onEnd).toHaveBeenCalledTimes(1);
  });

  it("does not run while paused and cancels the frame on pause", () => {
    const { rerender } = mount(true, () => {});
    expect(raf.pending()).toBe(1);
    rerender({ playing: false });
    expect(raf.pending()).toBe(0);
  });

  it("picks up a seek made while playing", () => {
    mount(true, () => {});
    act(() => raf.step(16));
    act(() => store.setRatio(0.5));
    act(() => raf.step(16));
    expect(store.getRatio()).toBeCloseTo(0.5 + 16 / (DURATION_S * 1000), 6);
  });
});
