import { Sliders } from "lucide-react";
import { useId } from "react";
import type { PhotoCardStyle, RenderSpecV2 } from "../../lib/api/types";

export interface PhotoDisplaySettingsProps {
  spec: RenderSpecV2;
  onUpdateSpec: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
}

export function PhotoDisplaySettings({ spec, onUpdateSpec }: PhotoDisplaySettingsProps) {
  const headingId = useId();
  const showPhotosId = useId();
  const cardStyleId = useId();
  const displayDurationId = useId();
  const groupGapId = useId();
  const pauseOnPhotoId = useId();

  return (
    <section
      role="group"
      aria-labelledby={headingId}
      data-testid="photo-display-settings"
      className="space-y-2 text-xs"
    >
      <h3 id={headingId} className="flex items-center gap-1.5 px-0.5 text-xs font-semibold text-ink">
        <Sliders className="h-3.5 w-3.5 text-sky-accent" aria-hidden="true" />
        <span>Photo display</span>
      </h3>

      <div className="space-y-2.5 rounded-md border border-border bg-canvas/60 p-2.5">
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={showPhotosId} className="cursor-pointer text-ink">
            Show photo stops
          </label>
          <input
            id={showPhotosId}
            type="checkbox"
            checked={spec.show_photos}
            onChange={(e) => onUpdateSpec({ show_photos: e.currentTarget.checked })}
            className="cursor-pointer accent-sky-accent"
          />
        </div>

        {spec.show_photos ? (
          <div className="space-y-2.5 border-t border-border/70 pt-2.5">
            <div className="space-y-1">
              <label htmlFor={cardStyleId} className="block font-medium text-ink-muted">
                Photo card style
              </label>
              <select
                id={cardStyleId}
                value={spec.photo_card_style}
                onChange={(e) =>
                  onUpdateSpec({ photo_card_style: e.currentTarget.value as PhotoCardStyle })
                }
                className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus-visible:border-sky-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-sky-accent"
              >
                <option value="corner">Corner card</option>
                <option value="polaroid">Polaroid + pin leader</option>
                <option value="cinematic">Cinematic Ken Burns</option>
                <option value="cinematic_stop">Cinematic Photo Stop</option>
              </select>
            </div>

            <div className="space-y-1">
              <div className="flex items-center justify-between text-ink-muted">
                <label htmlFor={displayDurationId}>Photo display duration</label>
                <span className="tabular-telemetry text-ink">{spec.photo_display_seconds}s</span>
              </div>
              <input
                id={displayDurationId}
                type="range"
                min={0.5}
                max={10}
                step={0.5}
                value={spec.photo_display_seconds}
                aria-valuetext={`${spec.photo_display_seconds}s`}
                onChange={(e) =>
                  onUpdateSpec({ photo_display_seconds: Number(e.currentTarget.value) })
                }
                className="w-full accent-sky-accent"
              />
            </div>

            {spec.photo_card_style === "cinematic_stop" ? (
              <div className="flex items-center justify-between gap-2">
                <label htmlFor={groupGapId} className="text-ink">
                  Group photos within (seconds)
                </label>
                <input
                  id={groupGapId}
                  type="number"
                  min={0}
                  max={180}
                  step="any"
                  value={spec.photo_group_gap_seconds}
                  onChange={(e) => {
                    const gap = e.currentTarget.valueAsNumber;
                    if (Number.isFinite(gap)) {
                      onUpdateSpec({ photo_group_gap_seconds: Math.min(180, Math.max(0, gap)) });
                    }
                  }}
                  className="w-20 shrink-0 rounded-md border border-border bg-elevated px-2 py-1 tabular-telemetry text-ink focus-visible:border-sky-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-sky-accent"
                />
              </div>
            ) : (
              <div className="flex items-center justify-between gap-2">
                <label htmlFor={pauseOnPhotoId} className="cursor-pointer text-ink">
                  Pause timeline on photos
                </label>
                <input
                  id={pauseOnPhotoId}
                  type="checkbox"
                  checked={spec.pause_on_photo}
                  onChange={(e) => onUpdateSpec({ pause_on_photo: e.currentTarget.checked })}
                  className="cursor-pointer accent-sky-accent"
                />
              </div>
            )}
          </div>
        ) : null}
      </div>
    </section>
  );
}
