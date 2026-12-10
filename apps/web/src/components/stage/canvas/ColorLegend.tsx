/** Legend for the color-by-metric track mode. */
import { type RenderSpecV2 } from "../../../lib/api/types";
import { type EvaluatedTimelineState } from "../../../lib/geo/timeline";
import { type StageLayout } from "./types";

export function ColorLegend({
  colorLegend,
  stops,
  colorBy,
}: {
  colorLegend: NonNullable<StageLayout["colorLegend"]>;
  stops: NonNullable<EvaluatedTimelineState["colorLegendStops"]>;
  colorBy: RenderSpecV2["color_by"];
}) {
  return (
    <div
      data-testid="color-by-legend"
      className="pointer-events-none absolute z-20 flex flex-wrap items-center gap-1.5 rounded-md border border-white/15 bg-canvas/85 px-2.5 py-1 text-[10px] text-ink shadow-md backdrop-blur-md"
      style={{
        left: `${colorLegend.rect.x}px`,
        top: `${colorLegend.rect.y}px`,
        maxWidth: `${colorLegend.rect.width}px`,
      }}
    >
      <span className="font-semibold uppercase tracking-wide text-ink-muted">
        {colorBy}
      </span>
      <div className="flex flex-wrap items-center gap-1">
        {stops.map((stop, idx) => (
          <span key={`${stop.label}-${idx}`} className="inline-flex items-center gap-1">
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: stop.color }}
              aria-hidden="true"
            />
            <span className="tabular-telemetry text-[9px] text-ink-muted">{stop.label}</span>
          </span>
        ))}
      </div>
    </div>
  );
}
