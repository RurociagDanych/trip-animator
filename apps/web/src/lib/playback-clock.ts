// Browsers pause requestAnimationFrame in background tabs, so the first frame after a
// return carries a gap of seconds or minutes. 100 ms is six frames at 60 Hz: larger than
// any normal jank spike, small enough that the playhead never visibly jumps.
export const MAX_FRAME_DT_MS = 100;

/** Clamps a requestAnimationFrame delta to [0, MAX_FRAME_DT_MS] so a tab return cannot skip playback. */
export function clampFrameDelta(dtMs: number): number {
  if (Number.isNaN(dtMs) || dtMs < 0) return 0;
  return Math.min(dtMs, MAX_FRAME_DT_MS);
}
