/** Collapsible summary of ingest warnings across all stages. */
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
} from "lucide-react";

export interface AggregatedWarning {
  code: string;
  message: string;
  stageNames: string[];
}

interface StageWarningsSummaryProps {
  warnings: readonly AggregatedWarning[];
  expanded: boolean;
  onToggle: () => void;
}

export function StageWarningsSummary({ warnings: aggregatedWarnings, expanded, onToggle }: StageWarningsSummaryProps) {
  return (
      <div
        data-testid="stage-warnings-summary"
        className="rounded-md border border-amber-accent/35 bg-amber-accent/10 px-2.5 py-1.5 text-[10px] text-amber-accent"
      >
        <button
          type="button"
          onClick={onToggle}
          className="flex w-full items-center justify-between gap-1.5 text-left"
        >
          <div className="flex min-w-0 items-center gap-1.5">
            <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
            <span className="truncate font-medium">
              {aggregatedWarnings.length === 1
                ? aggregatedWarnings[0]!.message
                : `${aggregatedWarnings.length} ingest notices`}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {aggregatedWarnings.length === 1 &&
            aggregatedWarnings[0]!.stageNames.length > 1 ? (
              <span className="tabular-telemetry rounded bg-amber-accent/15 px-1 py-0.5 text-[9px]">
                {aggregatedWarnings[0]!.stageNames.length} stages
              </span>
            ) : null}
            {expanded ? (
              <ChevronDown className="h-3 w-3" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-3 w-3" aria-hidden="true" />
            )}
          </div>
        </button>

        {expanded ? (
          <ul className="mt-1.5 space-y-1 border-t border-amber-accent/25 pt-1.5">
            {aggregatedWarnings.map((w) => (
              <li key={`${w.code}-${w.message}`} className="leading-snug">
                <span>{w.message}</span>
                <span className="ml-1 opacity-80">
                  ({w.stageNames.join(", ")})
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
  );
}
