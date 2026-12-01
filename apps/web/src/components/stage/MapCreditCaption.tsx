import { formatMapAttributionCredits } from "../../lib/geo/map-attribution";

export const MAP_CREDIT_STRIP_PX = 16;
export const OSM_COPYRIGHT_URL = "https://www.openstreetmap.org/copyright";

const LINKED_WORD = "OpenStreetMap";

/**
 * Map credit line drawn at a constant 10 px outside the scaled stage frame.
 *
 * The credit inside the frame shrinks with the live preview, so live views and the shared film
 * page show this line as well. It carries the link to the OpenStreetMap copyright page, which the
 * in-frame credit cannot have.
 */
export function MapCreditCaption({ credits, className = "" }: { credits: readonly string[]; className?: string }) {
  const text = formatMapAttributionCredits(credits);
  const at = text.indexOf(LINKED_WORD);
  return (
    <p
      data-testid="map-credit-caption"
      className={`min-w-0 text-right text-[10px] leading-4 text-ink-muted ${className}`}
    >
      {at < 0 ? (
        text
      ) : (
        <>
          {text.slice(0, at)}
          <a
            href={OSM_COPYRIGHT_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="underline underline-offset-2 hover:text-ink"
          >
            {LINKED_WORD}
          </a>
          {text.slice(at + LINKED_WORD.length)}
        </>
      )}
    </p>
  );
}
