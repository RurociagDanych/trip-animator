/** Floating photo card shown for the active matched photo. */
import { type RenderSpecV2 } from "../../../lib/api/types";
import { formatDateInTimeZone } from "../../../lib/geo/format";
import { type ActivePhotoDisplay } from "../../../lib/geo/photos";
import { type ProjectedPhoto, type StageLayout } from "./types";

export interface PhotoStopCardProps {
  spec: RenderSpecV2;
  activePhoto: ActivePhotoDisplay;
  photoCard: NonNullable<StageLayout["photoCard"]>;
  projectedPhotos: readonly ProjectedPhoto[];
  overlayScale: number;
}

export function PhotoStopCard({ spec, activePhoto, photoCard, projectedPhotos, overlayScale }: PhotoStopCardProps) {
  const cardStyle = spec.photo_card_style ?? "corner";
  const cardRect = photoCard.rect;
  const cardScale = photoCard.scale;
  const baseW = cardRect.width / cardScale;
  const baseH = cardRect.height / cardScale;
  const left = cardRect.x + (cardRect.width - baseW) / 2;
  const top = cardRect.y + (cardRect.height - baseH) / 2;
  const activePinProj = projectedPhotos.find((p) => p.photo.id === activePhoto.photo.id);
  const cardCenterX = cardRect.x + cardRect.width / 2;
  const cardCenterY = cardRect.y + cardRect.height / 2;
  const imgScale =
    cardStyle === "cinematic" ? activePhoto.kenBurnsScale : 1;

  return (
    <>
      {cardStyle === "polaroid" && activePinProj ? (
        <svg
          className="pointer-events-none absolute inset-0 z-10 h-full w-full"
          aria-hidden="true"
        >
          <line
            data-testid="photo-leader"
            x1={activePinProj.x / overlayScale}
            y1={activePinProj.y / overlayScale}
            x2={cardCenterX}
            y2={cardCenterY}
            stroke="rgba(248, 250, 252, 0.85)"
            strokeWidth="1.5"
            strokeDasharray="4 3"
          />
        </svg>
      ) : null}
      <figure
        data-testid="photo-stop-card"
        data-photo-id={activePhoto.photo.id}
        data-photo-corner={photoCard.corner}
        data-photo-style={cardStyle}
        data-photo-position={spec.photo_card_position}
        data-photo-scale={cardScale}
        className={`pointer-events-none absolute z-20 flex flex-col overflow-hidden shadow-2xl ${
          cardStyle === "polaroid"
            ? "rounded-sm border border-slate-200 bg-[#f8fafc] p-2 pb-3 text-slate-900"
            : cardStyle === "cinematic"
              ? "rounded-xl border border-white/25 bg-black/95 text-ink"
              : "rounded-lg border border-white/20 bg-canvas/90 text-ink backdrop-blur-md"
        }`}
        style={{
          left: `${left}px`,
          top: `${top}px`,
          width: `${baseW}px`,
          height: `${baseH}px`,
          opacity: activePhoto.opacity,
          transform: `scale(${cardScale * activePhoto.scale})${cardStyle === "polaroid" ? " rotate(-1.5deg)" : ""}`,
          transformOrigin: "center center",
        }}
      >
        <div className="min-h-0 flex-1 overflow-hidden">
          <img
            src={activePhoto.photo.src}
            alt={activePhoto.photo.caption ?? "Trip photo stop"}
            className="h-full w-full object-cover"
            style={{
              transform: imgScale !== 1 ? `scale(${imgScale.toFixed(4)})` : undefined,
              transformOrigin: "center center",
            }}
          />
        </div>
        <figcaption
          className={`flex shrink-0 flex-col gap-0.5 px-2.5 py-1.5 text-[10px] leading-snug ${
            cardStyle === "polaroid" ? "text-slate-900" : "text-ink"
          }`}
        >
          <span className="line-clamp-2 font-medium break-words">
            {activePhoto.photo.caption || "Photo stop"}
          </span>
          {activePhoto.photo.takenAtUtc ? (
            <span
              className={`tabular-telemetry text-[9px] ${
                cardStyle === "polaroid" ? "text-slate-500" : "text-ink-muted"
              }`}
            >
              {formatDateInTimeZone(activePhoto.photo.takenAtUtc, spec.statistics_panels[0]?.time_zone ?? "UTC")}
            </span>
          ) : null}
        </figcaption>
      </figure>
    </>
  );
}
