/** Loading and error pills for stage geometry fetches. */
import { AlertTriangle, Loader2, RefreshCw } from "lucide-react";
import { type CanvasGeometryStatus } from "./types";

export function GeometryStatusBanners({ geometryStatus }: { geometryStatus: CanvasGeometryStatus }) {
  return (
    <div className="absolute top-3 left-3 z-30 flex flex-col gap-1.5">
      {geometryStatus.pendingCount > 0 ? (
        <div
          data-testid="geometry-loading-pill"
          className="inline-flex items-center gap-1.5 rounded-md border border-sky-accent/40 bg-canvas/85 px-2.5 py-1 text-[11px] font-medium text-ink shadow-md backdrop-blur-sm"
        >
          <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-accent" aria-hidden="true" />
          <span>
            Loading {geometryStatus.pendingCount} stage{geometryStatus.pendingCount > 1 ? "s" : ""}…
          </span>
        </div>
      ) : null}

      {geometryStatus.errorCount > 0 ? (
        <div
          role="alert"
          data-testid="geometry-error-banner"
          className="inline-flex items-center gap-2 rounded-md border border-coral-accent/50 bg-canvas/90 px-2.5 py-1.5 text-[11px] text-ink shadow-md backdrop-blur-sm"
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-coral-accent" aria-hidden="true" />
          <span>
            {geometryStatus.errorCount} stage geometry failed to load.
          </span>
          {geometryStatus.onRetryFailed ? (
            <button
              type="button"
              onClick={geometryStatus.onRetryFailed}
              className="inline-flex items-center gap-1 rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] font-semibold text-sky-accent hover:border-sky-accent"
            >
              <RefreshCw className="h-3 w-3" aria-hidden="true" />
              <span>Retry</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
