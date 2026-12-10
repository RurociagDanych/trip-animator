/** Banner shown while the user is choosing a photo pin position. */
import { MapPin, X } from "lucide-react";

export function PinModeBanner({ onCancelPinMode }: { onCancelPinMode?: () => void }) {
  return (
    <div
      data-testid="pin-mode-banner"
      className="absolute top-3 left-1/2 z-40 flex -translate-x-1/2 items-center gap-2 rounded-full border border-amber-accent bg-canvas/95 px-3.5 py-1.5 text-xs font-medium text-ink shadow-xl backdrop-blur-md"
    >
      <MapPin className="h-3.5 w-3.5 text-amber-accent" aria-hidden="true" />
      <span>Click anywhere on the map or route to snap photo pin</span>
      {onCancelPinMode ? (
        <button
          type="button"
          onClick={onCancelPinMode}
          aria-label="Cancel pin mode"
          className="rounded-full p-0.5 text-ink-muted hover:bg-elevated hover:text-ink"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}
