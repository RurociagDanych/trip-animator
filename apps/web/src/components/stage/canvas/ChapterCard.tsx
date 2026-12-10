/** Chapter title card shown at the start of a stage. */
import { type RenderSpecV2 } from "../../../lib/api/types";
import { formatDistance, formatElevation } from "../../../lib/geo/format";
import { type EvaluatedTimelineState } from "../../../lib/geo/timeline";
import { ActivityIcon } from "../../icons";
import { type StageLayout } from "./types";

export function ChapterCard({
  chapterCard,
  placement,
  units,
}: {
  chapterCard: NonNullable<EvaluatedTimelineState["chapterCard"]>;
  placement: NonNullable<StageLayout["chapterCard"]>;
  units: RenderSpecV2["units"];
}) {
  return (
    <div
      data-testid="chapter-card"
      className="pointer-events-none absolute z-20 rounded-lg border border-white/20 bg-canvas/90 px-3.5 py-2.5 shadow-2xl backdrop-blur-md"
      style={{
        left: `${placement.rect.x}px`,
        top: `${placement.rect.y}px`,
        width: `${placement.rect.width / placement.scale}px`,
        transform: placement.scale === 1 ? undefined : `scale(${placement.scale})`,
        transformOrigin: placement.scale === 1 ? undefined : "top left",
        opacity: chapterCard.opacity,
      }}
    >
      <div className="flex items-center justify-between gap-2 text-[10px] font-semibold uppercase tracking-wider text-amber-accent">
        <span className="inline-flex items-center gap-1.5">
          <ActivityIcon
            type={chapterCard.activityType}
            size={13}
            accentColor="#f59e0b"
          />
          <span>Day {chapterCard.dayIndex}</span>
        </span>
        <span className="tabular-telemetry text-ink-muted">
          {formatDistance(chapterCard.distanceM, units)} • +
          {formatElevation(chapterCard.elevationGainM, units)}
        </span>
      </div>
      <div className="mt-1 truncate text-sm font-semibold text-ink">
        {chapterCard.title}
      </div>
    </div>
  );
}
