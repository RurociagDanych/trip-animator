import { Loader2 } from "lucide-react";
import { memo, useMemo } from "react";
import { selectPreviewPhotoUrls, usePhotoPreloader } from "../../lib/geo/photo-preload";
import type { MatchedPhoto } from "../../lib/geo/photos";

export interface PhotoPreloadBarProps {
  photos: readonly MatchedPhoto[];
  enabled: boolean;
  className?: string;
}

export const PhotoPreloadBar = memo(function PhotoPreloadBar({
  photos,
  enabled,
  className = "px-4",
}: PhotoPreloadBarProps) {
  const urls = useMemo(() => selectPreviewPhotoUrls(photos), [photos]);
  const state = usePhotoPreloader(urls, enabled);

  if (!state.isLoading) {
    return null;
  }

  return (
    <div
      data-testid="photo-preload-bar"
      className={`flex shrink-0 items-center gap-2.5 border-t border-border bg-surface/90 py-1.5 text-[11px] text-ink-muted ${className}`}
    >
      <Loader2 className="h-3 w-3 shrink-0 animate-spin text-sky-accent" aria-hidden="true" />
      <span className="tabular-telemetry shrink-0 font-medium text-ink-muted">
        Loading photos {state.settled}/{state.total}
      </span>
      <div
        role="progressbar"
        aria-label="Loading preview photos"
        aria-valuemin={0}
        aria-valuemax={state.total}
        aria-valuenow={state.settled}
        className="h-1.5 min-w-[80px] flex-1 overflow-hidden rounded-full bg-elevated"
      >
        <div
          data-testid="photo-preload-fill"
          className="h-full rounded-full bg-sky-accent transition-[width] duration-150 ease-out"
          style={{ width: `${Math.round(state.progressRatio * 100)}%` }}
        />
      </div>
    </div>
  );
});
