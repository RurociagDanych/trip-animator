export const VISUAL_CROSSING_URL = "https://www.visualcrossing.com/";

/** Weather provider credit required wherever weather is shown (Visual Crossing terms). */
export function WeatherCredit({ className = "text-ink-muted" }: { className?: string }) {
  return (
    <p data-testid="weather-credit" className={className}>
      Weather Data Provided by{" "}
      <a
        href={VISUAL_CROSSING_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="underline hover:text-ink"
      >
        Visual Crossing
      </a>
    </p>
  );
}
