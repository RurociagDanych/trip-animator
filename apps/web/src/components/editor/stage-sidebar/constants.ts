/** Static option lists for the stage editor form. */
import type { StageFocusMode, TransitionIcon } from "../../../lib/api/types";

export const STAGE_COLOR_SWATCHES = [
  "#38bdf8",
  "#14b8a6",
  "#f59e0b",
  "#f97316",
  "#ec4899",
  "#a855f7",
  "#22c55e",
] as const;

export const TRANSITION_OPTIONS: readonly { value: TransitionIcon; label: string }[] = [
  { value: "none", label: "None" },
  { value: "bed", label: "Hotel / Bed" },
  { value: "tent", label: "Camp / Tent" },
  { value: "meal", label: "Meal" },
  { value: "coffee", label: "Coffee" },
  { value: "transport", label: "Transport" },
];

export const STAGE_FOCUS_PRESETS: readonly {
  mode: StageFocusMode;
  label: string;
  hint: string;
}[] = [
  { mode: "auto", label: "Auto", hint: "1×" },
  { mode: "close", label: "Close", hint: "Zoom 13.8 · 0.7×" },
  { mode: "street", label: "Street Focus", hint: "Zoom 15.8 · 0.2×" },
  { mode: "custom", label: "Custom", hint: "Manual zoom & pace" },
];

export const QUICK_PACE_OPTIONS = [0.05, 0.1, 0.25, 0.5, 1, 2] as const;
