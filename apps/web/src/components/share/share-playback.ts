import { useEffect, useRef, useSyncExternalStore } from "react";
import { clampFrameDelta } from "../../lib/playback-clock";
import type { PlaybackSpeed } from "../../lib/state/editor-store";

export interface PlayheadStore {
  getRatio: () => number;
  setRatio: (ratio: number) => void;
  subscribe: (listener: () => void) => () => void;
}

/** Creates a tiny external store for the playhead so per-frame updates skip the page component. */
export function createPlayheadStore(initialRatio = 0): PlayheadStore {
  let ratio = initialRatio;
  const listeners = new Set<() => void>();
  return {
    getRatio: () => ratio,
    setRatio(next) {
      if (next === ratio) return;
      ratio = next;
      for (const listener of [...listeners]) listener();
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

/** Subscribes the calling component to the playhead ratio. */
export function usePlayheadRatio(store: PlayheadStore): number {
  return useSyncExternalStore(store.subscribe, store.getRatio, store.getRatio);
}

export interface SharePlaybackLoopOptions {
  store: PlayheadStore;
  isPlaying: boolean;
  playbackSpeed: PlaybackSpeed;
  durationS: number;
  onEnd: () => void;
}

/** Runs the share requestAnimationFrame loop, writing the playhead to the store instead of React state. */
export function useSharePlaybackLoop({
  store,
  isPlaying,
  playbackSpeed,
  durationS,
  onEnd,
}: SharePlaybackLoopOptions): void {
  // The loop must not restart when the parent passes a fresh callback each render.
  const onEndRef = useRef(onEnd);
  useEffect(() => {
    onEndRef.current = onEnd;
  });

  useEffect(() => {
    if (!isPlaying) {
      return;
    }
    let rafId = 0;
    let lastTs = performance.now();
    const durationMs = Math.max(1000, durationS * 1000);

    const tick = (now: number) => {
      const dt = clampFrameDelta(now - lastTs);
      lastTs = now;
      const next = store.getRatio() + (dt * playbackSpeed) / durationMs;
      if (next >= 1) {
        store.setRatio(1);
        onEndRef.current();
        return;
      }
      store.setRatio(next);
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [store, isPlaying, playbackSpeed, durationS]);
}
