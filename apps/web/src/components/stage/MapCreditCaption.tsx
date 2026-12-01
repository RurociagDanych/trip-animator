import { MAP_CREDIT_CHAR_WIDTH_PX, MAP_CREDIT_WRAP_SLACK_PX } from "../../lib/geo/layout";
import { formatMapAttributionCredits } from "../../lib/geo/map-attribution";

export const MAP_CREDIT_STRIP_PX = 16;
export const OSM_COPYRIGHT_URL = "https://www.openstreetmap.org/copyright";

const LINKED_WORD = "OpenStreetMap";
// The chip's 10 px tabular text is a little wider per character than the credit; padding and
// border add 18 px, and the strip's gap-x-3 adds 12 px between the chip and the credit.
const CHIP_CHAR_WIDTH_PX = 6.2;
const CHIP_CHROME_PX = 18;
const STRIP_GAP_PX = 12;

/**
 * Rows the live credit strip needs at `dockWidth`: the chip and the credit share a row when both
 * fit, otherwise the chip takes its own row and the credit wraps over as many as it needs.
 */
export function creditStripRows(credits: readonly string[], chipLabel: string | null, dockWidth: number): number {
  const width = Math.max(1, dockWidth);
  const textW = formatMapAttributionCredits(credits).length * MAP_CREDIT_CHAR_WIDTH_PX;
  const chipW = chipLabel === null ? 0 : chipLabel.length * CHIP_CHAR_WIDTH_PX + CHIP_CHROME_PX;
  // Word wrapping leaves lines short of the full width, as in the in-frame credit estimate.
  const lines = textW <= width ? 1 : Math.ceil(textW / Math.max(1, width - MAP_CREDIT_WRAP_SLACK_PX));
  if (chipLabel === null || chipW + STRIP_GAP_PX + textW <= width) {
    return lines;
  }
  return 1 + lines;
}

/**
 * Map credit line drawn at a constant 10 px outside the scaled stage frame.
 *
 * The credit inside the frame shrinks with the live preview, so live views and the shared film
 * page show this line as well. It carries the link to the OpenStreetMap copyright page, which the
 * in-frame credit cannot have.
 */
export function MapCreditCaption({ credits, className = "text-right" }: { credits: readonly string[]; className?: string }) {
  const text = formatMapAttributionCredits(credits);
  const at = text.indexOf(LINKED_WORD);
  return (
    <p
      data-testid="map-credit-caption"
      className={`min-w-0 text-[10px] leading-4 text-ink-muted ${className}`}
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
