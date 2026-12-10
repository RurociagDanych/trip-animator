/** Labelled range slider shared by overlay scale controls. */
import { OVERLAY_SCALE_MAX, OVERLAY_SCALE_MIN, OVERLAY_SCALE_STEP } from "../../../lib/api/types";

interface OverlayScaleSliderProps {
  label: string;
  caption?: string;
  value: number;
  onChange: (value: number) => void;
}

export function OverlayScaleSlider({ label, caption = "Scale", value, onChange }: OverlayScaleSliderProps) {
  return (
    <label className="block space-y-1 rounded-md border border-border/70 bg-canvas/50 p-2.5">
      <div className="flex justify-between text-ink-muted">
        <span>{caption}</span>
        <span className="tabular-telemetry text-ink">{value.toFixed(1)}×</span>
      </div>
      <input
        type="range"
        aria-label={label}
        min={OVERLAY_SCALE_MIN}
        max={OVERLAY_SCALE_MAX}
        step={OVERLAY_SCALE_STEP}
        value={value}
        onChange={(e) => onChange(Number(e.currentTarget.value))}
        className="w-full accent-sky-accent"
      />
    </label>
  );
}
