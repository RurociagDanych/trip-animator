/** One collapsible day section listing its stage rows. */
import type { Dispatch, SetStateAction } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Calendar,
  ChevronDown,
  ChevronRight,
  Focus,
  GripVertical,
  Trash2,
} from "lucide-react";
import type { RenderSpecV2, StageOut } from "../../../lib/api/types";
import {
  formatDistance,
  formatElevation,
  formatStageCalendarDate,
  formatStageTimeWindow,
} from "../../../lib/geo/format";
import { ActivityIcon, getActivityIconMeta } from "../../icons";
import { TransitionBadgeIcon } from "./TransitionBadgeIcon";
import { formatStageFocusBadge } from "./format";

interface StageDayGroupProps {
  dayNum: number;
  dayStages: readonly StageOut[];
  isCollapsed: boolean;
  spec: RenderSpecV2;
  selectedStageId: string | null;
  visualIndexById: ReadonlyMap<string, number>;
  visualStageCount: number;
  busyAction: string | null;
  confirmDeleteStageId: string | null;
  onToggleCollapsed: () => void;
  onSelectStage: (stageId: string | null) => void;
  setDragStageId: (stageId: string | null) => void;
  setConfirmDeleteStageId: Dispatch<SetStateAction<string | null>>;
  handleDropReorder: (targetStageId: string) => Promise<void>;
  moveStage: (stageId: string, direction: -1 | 1) => Promise<void>;
  handleDeleteStage: (stageId: string) => Promise<void>;
}

export function StageDayGroup({
  dayNum,
  dayStages,
  isCollapsed,
  spec,
  selectedStageId,
  visualIndexById,
  visualStageCount,
  busyAction,
  confirmDeleteStageId,
  onToggleCollapsed,
  onSelectStage,
  setDragStageId,
  setConfirmDeleteStageId,
  handleDropReorder,
  moveStage,
  handleDeleteStage,
}: StageDayGroupProps) {
  const dayDistM = dayStages.reduce((acc, s) => acc + s.distance_m, 0);
  const firstStartedAt =
    dayStages.find((s) => Boolean(s.started_at))?.started_at ?? null;
  const dayDateLabel = formatStageCalendarDate(firstStartedAt);
  return (
    <div key={dayNum} className="space-y-1.5">
      <button
        type="button"
        aria-expanded={!isCollapsed}
        onClick={onToggleCollapsed}
        className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-[11px] font-medium text-ink-muted hover:bg-elevated/60 hover:text-ink"
      >
        <span className="inline-flex min-w-0 items-center gap-1">
          {isCollapsed ? (
            <ChevronRight className="h-3 w-3 shrink-0" aria-hidden="true" />
          ) : (
            <ChevronDown className="h-3 w-3 shrink-0" aria-hidden="true" />
          )}
          <span className="shrink-0">Day {dayNum}</span>
          {dayDateLabel ? (
            <span
              data-testid={`day-${dayNum}-date`}
              className="tabular-telemetry truncate font-normal text-ink-muted/80"
            >
              · {dayDateLabel}
            </span>
          ) : null}
        </span>
        <span className="tabular-telemetry shrink-0">
          {dayStages.length} stage{dayStages.length > 1 ? "s" : ""} •{" "}
          {formatDistance(dayDistM, spec.units)}
        </span>
      </button>

      {!isCollapsed ? (
        <ul className="space-y-1.5">
          {dayStages.map((stage) => {
            const isSelected = selectedStageId === stage.id;
            const colorHex = spec.stage_colors[stage.id] ?? spec.track_color;
            const transitionIcon = spec.stage_transitions[stage.id] ?? "none";
            const cameraOverride = spec.stage_camera_overrides?.[stage.id];
            const hasFocusBadge =
              cameraOverride !== undefined && cameraOverride.focus_mode !== "auto";
            const visualIdx = visualIndexById.get(stage.id) ?? 0;
            const stageDurationS =
              stage.elapsed_seconds > 0
                ? stage.elapsed_seconds
                : stage.moving_seconds;
            const timeWindow = formatStageTimeWindow(
              stage.started_at,
              stage.ended_at,
              stageDurationS,
            );

            return (
              <li
                key={stage.id}
                draggable
                onDragStart={() => setDragStageId(stage.id)}
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  e.preventDefault();
                  void handleDropReorder(stage.id);
                }}
                className={`rounded-md border transition-colors ${
                  isSelected
                    ? "border-sky-accent bg-elevated"
                    : "border-border bg-canvas/55 hover:border-border/90 hover:bg-elevated/60"
                }`}
              >
                <div className="flex items-start gap-1.5 p-2.5">
                  <GripVertical
                    className="mt-0.5 h-3.5 w-3.5 shrink-0 cursor-grab text-ink-muted/60"
                    aria-hidden="true"
                  />
                  <button
                    type="button"
                    onClick={() => onSelectStage(stage.id)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className="inline-flex min-w-0 items-center gap-1.5 text-xs font-medium text-ink">
                        <span
                          className="h-2.5 w-2.5 shrink-0 rounded-full"
                          style={{ backgroundColor: colorHex }}
                          aria-hidden="true"
                        />
                        <ActivityIcon
                          type={stage.activity_type}
                          size={14}
                          accentColor={colorHex}
                          duotoneOpacity={0.26}
                          className="shrink-0 text-ink"
                          title={getActivityIconMeta(stage.activity_type).label}
                        />
                        <span className="truncate">{stage.name}</span>
                      </span>
                      <div className="flex shrink-0 items-center gap-1">
                        {stage.warnings.length > 0 ? (
                          <span
                            title={stage.warnings.map((w) => w.message).join("; ")}
                            className="text-amber-accent"
                          >
                            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                          </span>
                        ) : null}
                        <span className="rounded border border-border bg-surface px-1.5 py-0.5 text-[10px] text-ink-muted">
                          {stage.source_format ?? stage.source_type}
                        </span>
                      </div>
                    </div>

                    {timeWindow ? (
                      <div
                        data-testid="stage-date-range"
                        className="tabular-telemetry mt-1 flex items-center gap-1 text-[11px] text-ink-muted"
                      >
                        <Calendar
                          className="h-3 w-3 shrink-0 text-ink-muted/75"
                          aria-hidden="true"
                        />
                        <span className="truncate">{timeWindow}</span>
                      </div>
                    ) : null}

                    <div className="tabular-telemetry mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] text-ink-muted">
                      <span>{formatDistance(stage.distance_m, spec.units)}</span>
                      <span>+{formatElevation(stage.elevation_gain_m, spec.units)}</span>
                      {transitionIcon !== "none" ? (
                        <span className="inline-flex items-center gap-1 text-amber-accent">
                          <TransitionBadgeIcon icon={transitionIcon} />
                          <span>{transitionIcon}</span>
                        </span>
                      ) : null}
                      {hasFocusBadge && cameraOverride ? (
                        <span
                          data-testid={`stage-focus-badge-${stage.id}`}
                          className="inline-flex items-center gap-1 rounded border border-sky-accent/40 bg-sky-accent/10 px-1.5 py-0.5 text-[10px] font-medium text-sky-accent"
                        >
                          <Focus className="h-2.5 w-2.5" aria-hidden="true" />
                          <span>{formatStageFocusBadge(cameraOverride)}</span>
                        </span>
                      ) : null}
                    </div>
                  </button>

                  <div className="flex shrink-0 flex-col gap-0.5">
                    <button
                      type="button"
                      aria-label={`Move ${stage.name} up`}
                      disabled={visualIdx === 0 || busyAction !== null}
                      onClick={(e) => {
                        e.stopPropagation();
                        void moveStage(stage.id, -1);
                      }}
                      className="rounded p-0.5 text-ink-muted hover:bg-surface hover:text-ink disabled:opacity-30"
                    >
                      <ArrowUp className="h-3 w-3" aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Move ${stage.name} down`}
                      disabled={visualIdx === visualStageCount - 1 || busyAction !== null}
                      onClick={(e) => {
                        e.stopPropagation();
                        void moveStage(stage.id, 1);
                      }}
                      className="rounded p-0.5 text-ink-muted hover:bg-surface hover:text-ink disabled:opacity-30"
                    >
                      <ArrowDown className="h-3 w-3" aria-hidden="true" />
                    </button>
                    {confirmDeleteStageId === stage.id ? (
                      <button
                        type="button"
                        aria-label={`Confirm delete ${stage.name}`}
                        title={`Click again to confirm deleting ${stage.name}`}
                        data-testid={`quick-delete-stage-${stage.id}`}
                        disabled={busyAction !== null}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleDeleteStage(stage.id);
                        }}
                        onBlur={() =>
                          setConfirmDeleteStageId((cur) =>
                            cur === stage.id ? null : cur,
                          )
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Escape") {
                            e.stopPropagation();
                            setConfirmDeleteStageId(null);
                          }
                        }}
                        className="rounded bg-coral-accent p-0.5 text-canvas hover:bg-coral-accent/90 focus:outline-none focus:ring-1 focus:ring-coral-accent disabled:opacity-30"
                      >
                        <Trash2 className="h-3 w-3" aria-hidden="true" />
                      </button>
                    ) : (
                      <button
                        type="button"
                        aria-label={`Delete ${stage.name}`}
                        title={`Delete ${stage.name}`}
                        data-testid={`quick-delete-stage-${stage.id}`}
                        disabled={busyAction !== null}
                        onClick={(e) => {
                          e.stopPropagation();
                          setConfirmDeleteStageId(stage.id);
                        }}
                        className="rounded p-0.5 text-ink-muted hover:bg-coral-accent/15 hover:text-coral-accent disabled:opacity-30"
                      >
                        <Trash2 className="h-3 w-3" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
