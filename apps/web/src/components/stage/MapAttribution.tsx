import { formatMapAttributionCredits } from "../../lib/geo/map-attribution";

/**
 * Map credit overlay in the stage's bottom-right corner.
 *
 * Lives in the stage React tree rather than MapLibre's attribution control because
 * the render route captures this DOM into MP4 frames; the MapLibre control is not in them.
 * It is drawn in frame pixels inside a frame layer, so the box the layout solver reserves
 * for it is the box the preview and the export draw.
 */
export function MapAttribution({ credits }: { credits: readonly string[] }) {
  return (
    <div
      data-testid="map-attribution"
      className="pointer-events-none absolute right-0 bottom-0 z-[70] max-w-full rounded-tl bg-canvas/80 px-2 py-0.5 text-[10px] leading-4 text-ink-muted backdrop-blur-sm"
    >
      {formatMapAttributionCredits(credits)}
    </div>
  );
}
