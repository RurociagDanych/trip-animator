/** Upload progress summary for the track drop zone. */
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Loader2,
  X,
} from "lucide-react";

export interface UploadQueueItem {
  key: string;
  filename: string;
  status: "uploading" | "succeeded" | "failed";
  error?: string;
}

interface UploadStatusProps {
  uploads: readonly UploadQueueItem[];
  expanded: boolean;
  onToggleExpanded: () => void;
  onDismiss: () => void;
}

export function UploadStatus({ uploads, expanded, onToggleExpanded, onDismiss }: UploadStatusProps) {
    const uploadingCount = uploads.filter((u) => u.status === "uploading").length;
    const succeededCount = uploads.filter((u) => u.status === "succeeded").length;
    const failedCount = uploads.filter((u) => u.status === "failed").length;
    const allDone = uploadingCount === 0;

    if (uploads.length === 1) {
      const item = uploads[0]!;
      return (
        <div
          aria-label="GPX upload status"
          className="flex items-center justify-between gap-2 rounded border border-border bg-canvas/70 px-2.5 py-1.5 text-[11px]"
        >
          <span className="truncate text-ink">{item.filename}</span>
          <div className="flex shrink-0 items-center gap-1.5">
            {item.status === "uploading" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-accent" aria-hidden="true" />
            ) : item.status === "succeeded" ? (
              <CheckCircle2 className="h-3.5 w-3.5 text-teal-accent" aria-hidden="true" />
            ) : (
              <span className="text-coral-accent">{item.error ?? "Error"}</span>
            )}
            {allDone ? (
              <button
                type="button"
                aria-label="Dismiss upload status"
                onClick={onDismiss}
                className="rounded p-0.5 text-ink-muted hover:text-ink"
              >
                <X className="h-3 w-3" aria-hidden="true" />
              </button>
            ) : null}
          </div>
        </div>
      );
    }

    return (
      <div
        aria-label="GPX upload status"
        data-testid="gpx-upload-summary"
        className="rounded-md border border-border bg-canvas/70 text-[11px]"
      >
        <div className="flex items-center justify-between gap-2 px-2.5 py-1.5">
          <button
            type="button"
            onClick={onToggleExpanded}
            className="inline-flex min-w-0 items-center gap-1.5 text-left text-ink hover:text-sky-accent"
          >
            {uploadingCount > 0 ? (
              <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-sky-accent" aria-hidden="true" />
            ) : failedCount > 0 ? (
              <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-accent" aria-hidden="true" />
            ) : (
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-teal-accent" aria-hidden="true" />
            )}
            <span className="truncate font-medium">
              {uploadingCount > 0
                ? `Uploading ${succeededCount + failedCount}/${uploads.length} tracks…`
                : failedCount > 0
                  ? `Uploaded ${succeededCount}/${uploads.length} tracks (${failedCount} failed)`
                  : `Uploaded ${succeededCount} track files`}
            </span>
            {expanded ? (
              <ChevronDown className="h-3 w-3 shrink-0 text-ink-muted" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-3 w-3 shrink-0 text-ink-muted" aria-hidden="true" />
            )}
          </button>
          {allDone ? (
            <button
              type="button"
              aria-label="Dismiss upload status"
              onClick={onDismiss}
              className="shrink-0 rounded p-0.5 text-ink-muted hover:text-ink"
            >
              <X className="h-3 w-3" aria-hidden="true" />
            </button>
          ) : null}
        </div>

        {expanded ? (
          <ul className="space-y-1 border-t border-border/70 px-2.5 py-1.5">
            {uploads.map((item) => (
              <li
                key={item.key}
                className="flex items-center justify-between gap-2 text-[10px]"
              >
                <span className="truncate text-ink-muted">{item.filename}</span>
                {item.status === "uploading" ? (
                  <Loader2 className="h-3 w-3 shrink-0 animate-spin text-sky-accent" aria-hidden="true" />
                ) : item.status === "succeeded" ? (
                  <CheckCircle2 className="h-3 w-3 shrink-0 text-teal-accent" aria-hidden="true" />
                ) : (
                  <span className="shrink-0 text-coral-accent">{item.error ?? "Error"}</span>
                )}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    );
}
