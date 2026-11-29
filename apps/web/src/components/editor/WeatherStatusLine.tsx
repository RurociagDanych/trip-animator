import {
  type ActivityWeatherOut,
  type StageWeatherOut,
  type WeatherSkipReason,
  type WeatherSyncOut,
} from "../../lib/api/types";
import type { WeatherSyncViewState } from "../../lib/query/useWeatherSync";
import { isWeatherSyncActive } from "../../lib/query/weather-queries";
import { WeatherCredit } from "../weather/WeatherCredit";

export const WEATHER_UNAVAILABLE_TEXT =
  "Weather is not configured on this server, so weather metrics are disabled.";

const SKIP_REASON_TEXT: Record<WeatherSkipReason, string> = {
  no_data: "no timestamps or GPS",
  too_long: "longer than 14 days",
  unreadable: "track could not be read",
};

export interface WeatherStatusLineProps {
  view: WeatherSyncViewState;
  stages: readonly { id: string; name: string }[];
}

function weatherStageList(weather: ActivityWeatherOut | undefined): StageWeatherOut[] {
  return Array.isArray(weather?.stages) ? weather.stages : [];
}

function failureText(
  sync: WeatherSyncOut | null,
  startFailed: boolean,
  startLimitMessage: string | null,
): string | null {
  if (startFailed) {
    return startLimitMessage ?? "Weather could not be fetched";
  }
  if (sync?.status !== "failed") {
    return null;
  }
  return sync.error_code === "quota_exhausted"
    ? "Weather limit reached, try again later"
    : "Weather could not be fetched";
}

const RETRY_CLASS = "text-xs font-medium text-sky-accent underline hover:text-ink";

/**
 * Weather Sync status above the weather metric checkboxes of a Statistics Panel: progress,
 * result or error, skipped stages and the provider credit. It only renders the state the
 * editor page loads, polls and starts.
 */
export function WeatherStatusLine({ view, stages }: WeatherStatusLineProps) {
  const { syncState, weather } = view;
  if (syncState && !syncState.weather_available) {
    return (
      <p data-testid="weather-status" className="text-ink-muted">
        {WEATHER_UNAVAILABLE_TEXT}
      </p>
    );
  }

  const sync = syncState?.sync ?? null;
  const fetching = isWeatherSyncActive(sync) || view.starting;
  const failure = fetching ? null : failureText(sync, view.startFailed, view.startLimitMessage);
  const hasSamples = weatherStageList(weather).some((stage) => stage.samples.length > 0);
  const needSyncCount = weatherStageList(weather).filter(
    (stage) => stage.state === "needs_sync",
  ).length;
  // A sync that just finished is followed by a weather reload; until it lands the loaded
  // stages are the ones from before the sync, so they are not reported as missing.
  const stillMissing =
    !fetching &&
    !failure &&
    !view.weatherReloading &&
    sync?.status === "succeeded" &&
    needSyncCount > 0;
  const fetched =
    !fetching && !failure && needSyncCount === 0 && (sync?.status === "succeeded" || hasSamples);

  const stageNames = new Map(stages.map((stage) => [stage.id, stage.name]));
  const skipReasons = new Map<string, WeatherSkipReason | null>();
  for (const stage of weatherStageList(weather)) {
    if (stage.state === "skipped") {
      skipReasons.set(stage.stage_id, stage.skip_reason);
    }
  }
  for (const stageId of sync?.skipped_stage_ids ?? []) {
    if (!skipReasons.has(stageId)) {
      skipReasons.set(stageId, null);
    }
  }
  const skipped = [...skipReasons.entries()].filter(([stageId]) => stageNames.has(stageId));

  return (
    <div data-testid="weather-status" aria-live="polite" className="space-y-1">
      {view.syncFailed ? (
        <div className="flex items-center justify-between gap-2">
          <p role="alert" className="text-amber-accent">
            The weather status could not be loaded.
          </p>
          <button type="button" onClick={view.onRetrySync} className={RETRY_CLASS}>
            Retry
          </button>
        </div>
      ) : null}

      {fetching ? (
        <>
          {sync && isWeatherSyncActive(sync) ? (
            <progress
              aria-label="Weather fetch progress"
              max={Math.max(1, sync.stages_total)}
              value={sync.stages_done}
              className="h-1.5 w-full"
            />
          ) : null}
          <p className="text-ink-muted">
            {sync && isWeatherSyncActive(sync)
              ? `Fetching weather... ${sync.stages_done} of ${sync.stages_total} stages`
              : "Fetching weather..."}
          </p>
        </>
      ) : null}

      {failure ? (
        <div className="flex items-center justify-between gap-2">
          <p role="alert" className="text-amber-accent">
            {failure}
          </p>
          <button type="button" onClick={view.onRetryFetch} className={RETRY_CLASS}>
            Retry
          </button>
        </div>
      ) : null}

      {stillMissing ? (
        <div className="flex items-center justify-between gap-2">
          <p className="text-amber-accent">
            {needSyncCount === 1
              ? "1 stage still needs weather"
              : `${needSyncCount} stages still need weather`}
          </p>
          <button type="button" onClick={view.onRetryFetch} className={RETRY_CLASS}>
            Retry
          </button>
        </div>
      ) : null}

      {fetched ? <p className="text-ink-muted">Weather fetched</p> : null}

      {skipped.length > 0 ? (
        <div data-testid="weather-skipped-warning" className="text-amber-accent">
          <p>No weather for these stages:</p>
          <ul className="list-disc pl-4">
            {skipped.map(([stageId, reason]) => (
              <li key={stageId}>
                {stageNames.get(stageId)}
                {reason ? ` (${SKIP_REASON_TEXT[reason]})` : ""}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <WeatherCredit />
    </div>
  );
}
