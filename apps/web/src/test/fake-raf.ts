import { vi } from "vitest";

export interface FakeRaf {
  clock: { now: number };
  step: (dtMs: number) => void;
  pending: () => number;
  restore: () => void;
}

export function installFakeRaf(): FakeRaf {
  const clock = { now: 1000 };
  let nextId = 1;
  const callbacks = new Map<number, FrameRequestCallback>();
  const nowSpy = vi.spyOn(performance, "now").mockImplementation(() => clock.now);
  const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
    const id = nextId++;
    callbacks.set(id, cb);
    return id;
  });
  const cancelSpy = vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => {
    callbacks.delete(id);
  });
  return {
    clock,
    step(dtMs) {
      clock.now += dtMs;
      const due = [...callbacks.entries()];
      callbacks.clear();
      for (const [, cb] of due) cb(clock.now);
    },
    pending: () => callbacks.size,
    restore() {
      nowSpy.mockRestore();
      rafSpy.mockRestore();
      cancelSpy.mockRestore();
    },
  };
}
