import type { ClimbCategory } from "../api/types";

export const CLIMB_CALLOUT_MIN_W = 136;
export const CLIMB_CALLOUT_MAX_W = 200;
export const CLIMB_PIN_LABEL_MAX_CHARS = 18;

const CALLOUT_CHROME_PX = 36;
const CALLOUT_CHAR_PX = 5.8;
const CALLOUT_WIDTH_STEP_PX = 4;
const CATEGORY_RANK: Record<ClimbCategory, number> = {
  HC: 0,
  "Cat 1": 1,
  "Cat 2": 2,
  "Cat 3": 3,
  "Cat 4": 4,
};

/**
 * Callout width in px for a summit name and its elevation text, clamped to 136..200.
 *
 * The solver, the rendered callout and the export all take the width from here, so the
 * text is never clipped by a box the solver sized differently. The per-character width is a
 * deliberately generous estimate of 9px semibold text; quantized so near-equal names share a width.
 */
export function estimateClimbCalloutWidth(name: string, elevLabel: string): number {
  const raw = CALLOUT_CHROME_PX + (name.length + elevLabel.length) * CALLOUT_CHAR_PX;
  const stepped = Math.ceil(raw / CALLOUT_WIDTH_STEP_PX) * CALLOUT_WIDTH_STEP_PX;
  return Math.min(CLIMB_CALLOUT_MAX_W, Math.max(CLIMB_CALLOUT_MIN_W, stepped));
}

/** Cuts a summit name to the pin label length, ending in an ellipsis when it was longer. */
export function truncatePinLabel(name: string): string {
  const chars = Array.from(name);
  if (chars.length <= CLIMB_PIN_LABEL_MAX_CHARS) return name;
  return `${chars.slice(0, CLIMB_PIN_LABEL_MAX_CHARS - 1).join("")}\u2026`;
}

export interface PinLabelMetrics {
  charPx: number;
  height: number;
  /** Distance from the pin centre up to the bottom of the label box. */
  rise: number;
}

export const SVG_PIN_LABEL_METRICS: PinLabelMetrics = { charPx: 4.4, height: 8, rise: 8 };
export const DOM_PIN_LABEL_METRICS: PinLabelMetrics = { charPx: 6, height: 12, rise: 12 };
export const PIN_LABEL_RISE_PX = DOM_PIN_LABEL_METRICS.rise + DOM_PIN_LABEL_METRICS.height;

export interface ClimbPinLabelCandidate {
  id: string;
  category: ClimbCategory;
  x: number;
  y: number;
  label: string;
}

/**
 * Returns the ids of pins whose label is drawn.
 *
 * Pins in `hiddenIds` (callout of the same climb visible) lose their label first. Among the
 * rest, the harder climb by category keeps its label when two overlap; ties go to the earlier
 * entry, so callers pass climbs in summit order.
 */
export function resolveClimbPinLabels(
  pins: readonly ClimbPinLabelCandidate[],
  hiddenIds: ReadonlySet<string> = new Set(),
  metrics: PinLabelMetrics = SVG_PIN_LABEL_METRICS,
): Set<string> {
  const order = pins
    .map((pin, index) => ({ pin, index }))
    .filter(({ pin }) => !hiddenIds.has(pin.id))
    .sort(
      (a, b) =>
        CATEGORY_RANK[a.pin.category] - CATEGORY_RANK[b.pin.category] || a.index - b.index,
    );
  const kept: { left: number; right: number; top: number; bottom: number }[] = [];
  const shown = new Set<string>();
  for (const { pin } of order) {
    const half = (pin.label.length * metrics.charPx) / 2;
    const box = {
      left: pin.x - half,
      right: pin.x + half,
      top: pin.y - metrics.rise - metrics.height,
      bottom: pin.y - metrics.rise,
    };
    const overlaps = kept.some(
      (k) =>
        box.left < k.right && box.right > k.left && box.top < k.bottom && box.bottom > k.top,
    );
    if (overlaps) continue;
    kept.push(box);
    shown.add(pin.id);
  }
  return shown;
}
