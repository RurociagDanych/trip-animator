import { Sliders } from "lucide-react";
import { useId, useRef } from "react";
import {
  PHOTO_CARD_SCALE_DEFAULT,
  PHOTO_CARD_SCALE_MAX,
  PHOTO_CARD_SCALE_MIN,
  PHOTO_CARD_SCALE_STEP,
  resolvePhotoCardPosition,
  resolvePhotoCardScale,
  type PhotoCardStyle,
  type RenderSpecV2,
} from "../../lib/api/types";

export interface PhotoDisplaySettingsProps {
  spec: RenderSpecV2;
  onUpdateSpec: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
}

export function PhotoDisplaySettings({ spec, onUpdateSpec }: PhotoDisplaySettingsProps) {
  const headingId = useId();
  const showPhotosId = useId();
  const cardStyleId = useId();
  const cardSizeId = useId();
  const cardPositionId = useId();
  const displayDurationId = useId();
  const groupGapId = useId();
  const pauseOnPhotoId = useId();
  const cardSizeInputRef = useRef<HTMLInputElement>(null);

  const photoCardScale = resolvePhotoCardScale(spec.photo_card_scale);
  const isCustomPhotoCardScale = Math.abs(photoCardScale - PHOTO_CARD_SCALE_DEFAULT) >= 1e-6;
  const photoCardPosition = resolvePhotoCardPosition(spec.photo_card_position);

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

            {spec.photo_card_style !== "cinematic_stop" ? (
              <>
                <div className="space-y-1">
                  <div className="flex items-center justify-between gap-2 text-ink-muted">
                    <label htmlFor={cardSizeId}>Photo card size</label>
                    <div className="flex items-center gap-1.5">
                      <span className="tabular-telemetry text-ink">
                        {photoCardScale.toFixed(2)}×
                      </span>
                      {isCustomPhotoCardScale ? (
                        <button
                          type="button"
                          aria-label="Reset photo card size"
                          title="Reset to 1.00×"
                          onClick={() => {
                            onUpdateSpec(
                              { photo_card_scale: PHOTO_CARD_SCALE_DEFAULT },
                              null,
                            );
                            cardSizeInputRef.current?.focus();
                          }}
                          className="rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] font-semibold text-ink-muted transition-colors hover:text-ink"
                        >
                          Reset
                        </button>
                      ) : null}
                    </div>
                  </div>
                  <input
                    ref={cardSizeInputRef}
                    id={cardSizeId}
                    type="range"
                    min={PHOTO_CARD_SCALE_MIN}
                    max={PHOTO_CARD_SCALE_MAX}
                    step={PHOTO_CARD_SCALE_STEP}
                    value={photoCardScale}
                    aria-valuetext={`${photoCardScale.toFixed(2)}×`}
                    onChange={(e) => {
                      const raw = e.currentTarget.value;
                      if (raw.trim() === "") {
                        return;
                      }
                      const parsed = Number(raw);
                      if (!Number.isFinite(parsed)) {
                        return;
                      }
                      onUpdateSpec({
                        photo_card_scale: resolvePhotoCardScale(
                          Math.round(parsed * 100) / 100,
                        ),
                      });
                    }}
                    className="w-full accent-sky-accent"
                  />
                </div>

                <div className="space-y-1">
                  <label htmlFor={cardPositionId} className="block font-medium text-ink-muted">
                    Photo card position
                  </label>
                  <select
                    id={cardPositionId}
                    value={photoCardPosition}
                    onChange={(e) =>
                      onUpdateSpec({
                        photo_card_position: resolvePhotoCardPosition(e.currentTarget.value),
                      })
                    }
                    className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus-visible:border-sky-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-sky-accent"
                  >
                    <option value="auto">Auto (avoid overlays)</option>
                    <option value="top-left">Top left</option>
                    <option value="top-center">Top center</option>
                    <option value="top-right">Top right</option>
                    <option value="bottom-left">Bottom left</option>
                    <option value="bottom-center">Bottom center</option>
                    <option value="bottom-right">Bottom right</option>
                  </select>
                </div>
              </>
            ) : null}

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
