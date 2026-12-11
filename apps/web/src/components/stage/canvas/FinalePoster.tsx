/** Closing summary poster with trip totals. */
import { type RenderSpecV2 } from "../../../lib/api/types";
import { formatDistance, formatElapsedTime, formatElevation } from "../../../lib/geo/format";
import { type TimelineStage } from "../../../lib/geo/timeline";
import { type StageLayout, type TripTotals } from "./types";

export interface FinalePosterProps {
  placement: NonNullable<StageLayout["finalePoster"]>;
  stages: readonly TimelineStage[];
  totalStats?: TripTotals;
  projectTitle?: string;
  units: RenderSpecV2["units"];
}

export function FinalePoster({ placement, stages, totalStats, projectTitle, units }: FinalePosterProps) {
  const summaryDistance =
    totalStats?.distanceM ??
    stages.reduce((acc, s) => acc + s.distanceM, 0);
  const summaryElev =
    totalStats?.elevationGainM ??
    stages.reduce((acc, s) => acc + s.elevationGainM, 0);
  const summaryMoving =
    totalStats?.movingSeconds ??
    stages.reduce((acc, s) => acc + s.movingSeconds, 0);
  const summaryStages = totalStats?.stageCount ?? stages.length;

  return (
    <div
      data-testid="finale-poster-card"
      className="pointer-events-none absolute z-30 flex flex-col justify-between rounded-xl border border-white/25 bg-canvas/92 p-4 shadow-2xl backdrop-blur-md"
      style={{
        left: `${placement.rect.x}px`,
        top: `${placement.rect.y}px`,
        width: `${placement.rect.width}px`,
        minHeight: `${placement.rect.height}px`,
      }}
    >
      <div>
        <div className="text-[10px] font-semibold uppercase tracking-widest text-amber-accent">
          Expedition Complete
        </div>
        <h2 className="mt-1 truncate text-base font-bold text-ink">
          {projectTitle || "Trip Summary"}
        </h2>
      </div>
      <div className="tabular-telemetry mt-3 grid grid-cols-2 gap-3 border-t border-white/15 pt-3 text-xs">
        <div>
          <div className="text-[10px] text-ink-muted">Distance</div>
          <div className="font-semibold text-ink">
            {formatDistance(summaryDistance, units)}
          </div>
        </div>
        <div>
          <div className="text-[10px] text-ink-muted">Elevation Gain</div>
          <div className="font-semibold text-teal-accent">
            +{formatElevation(summaryElev, units)}
          </div>
        </div>
        <div>
          <div className="text-[10px] text-ink-muted">Moving Time</div>
          <div className="font-semibold text-ink">
            {formatElapsedTime(summaryMoving)}
          </div>
        </div>
        <div>
          <div className="text-[10px] text-ink-muted">Stages</div>
          <div className="font-semibold text-ink">{summaryStages}</div>
        </div>
      </div>
    </div>
  );
}
