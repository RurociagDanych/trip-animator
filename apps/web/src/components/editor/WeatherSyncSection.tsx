import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CloudSun } from "lucide-react";
import { ApiError } from "../../lib/api/client";
import { weatherApi } from "../../lib/api/endpoints";
import {
  type ActivityWeatherOut,
  type StageWeatherOut,
  type StatisticsPanelConfig,
  usesWeatherMetric,
  type WeatherSkipReason,
  type WeatherSyncOut,
  type WeatherSyncStateOut,
} from "../../lib/api/types";
import { isWeatherSyncActive, weatherSyncQueryKey } from "../../lib/query/weather-queries";

const VISUAL_CROSSING_URL = "https://www.visualcrossing.com/";

const SKIP_REASON_TEXT: Record<WeatherSkipReason, string> = {
  no_data: "no timestamps or GPS",
  too_long: "longer than 14 days",
  unreadable: "track could not be read",
};

/** Weather state the editor page loads and polls; the section only renders it. */
export interface WeatherSyncViewState {
  /** Weather Sync status as loaded and polled by the editor page. */
  syncState: WeatherSyncStateOut | undefined;
  /** True when the last status request failed for good. */
  syncFailed: boolean;
  onRetrySync: () => void;
  weather: ActivityWeatherOut | undefined;
  /** True once the Activity Weather request has succeeded. */
  weatherLoaded: boolean;
}

export interface WeatherSyncSectionProps extends WeatherSyncViewState {
  projectId: string;
  stages: readonly { id: string; name: string }[];
  panels: readonly Pick<StatisticsPanelConfig, "metrics">[];
}

function weatherStageList(weather: ActivityWeatherOut | undefined): StageWeatherOut[] {
  return Array.isArray(weather?.stages) ? weather.stages : [];
}

function hasLoadedWeather(weather: ActivityWeatherOut | undefined): boolean {
  return weatherStageList(weather).some((stage) => stage.samples.length > 0);
}

function failureText(sync: WeatherSyncOut): string | null {
  if (sync.status !== "failed") {
    return null;
  }
  if (sync.error_code === "quota_exhausted") {
    return "The weather quota or rate limit was reached. Try again later; weather already fetched is kept.";
  }
  return "The weather provider returned an error. Try again later; weather already fetched is kept.";
}

/**
 * Weather Sync controls of the HUD tab. It renders the state the editor page loads and
 * polls, so closing the tab never stops a sync from being observed; it only starts syncs.
 */
export function WeatherSyncSection({
  projectId,
  stages,
  panels,
  syncState,
  syncFailed,
  onRetrySync,
  weather,
  weatherLoaded,
}: WeatherSyncSectionProps) {
  const queryClient = useQueryClient();

  const startMutation = useMutation<WeatherSyncOut, Error>({
    mutationFn: () => weatherApi.startSync(projectId),
    onSuccess: (sync) => {
      queryClient.setQueryData<WeatherSyncStateOut>(weatherSyncQueryKey(projectId), {
        weather_available: true,
        sync,
      });
    },
  });

  const sync = syncState?.sync ?? null;
  const active = isWeatherSyncActive(sync);
  const available = syncState?.weather_available === true;
  const statusKnown = syncState !== undefined;

  const failure = sync ? failureText(sync) : null;
  const startError = startMutation.error
    ? startMutation.error instanceof ApiError
      ? startMutation.error.message
      : "Could not start the weather fetch."
    : null;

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
  const needsSyncCount = weatherStageList(weather).filter((stage) => stage.state === "needs_sync").length;

  const weatherSelected = usesWeatherMetric(panels);
  const showMissingHint = weatherSelected && weatherLoaded && !hasLoadedWeather(weather);
  const showNeedsSyncHint = weatherSelected && !showMissingHint && needsSyncCount > 0 && !active;
  const disabled = !statusKnown || !available || active || startMutation.isPending;

  return (
    <section
      role="group"
      aria-label="Weather"
      className="space-y-3 rounded-md border border-border p-3"
    >
      <div className="flex items-center gap-2">
        <CloudSun className="h-4 w-4 text-sky-accent" aria-hidden="true" />
        <h3 className="font-semibold text-ink">Weather</h3>
      </div>

      <button
        type="button"
        disabled={disabled}
        onClick={() => startMutation.mutate()}
        className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs font-medium text-ink hover:border-sky-accent disabled:cursor-not-allowed disabled:opacity-60"
      >
        {active || startMutation.isPending ? "Fetching weather..." : "Fetch weather"}
      </button>

      {statusKnown && !available ? (
        <p className="text-ink-muted">
          Weather is not configured on this server, so it cannot be fetched.
        </p>
      ) : null}
      {syncFailed ? (
        <div className="flex items-center justify-between gap-2">
          <p role="alert" className="text-amber-accent">
            The weather status could not be loaded.
          </p>
          <button
            type="button"
            onClick={onRetrySync}
            className="rounded-md border border-border bg-elevated px-2 py-1 text-xs font-medium text-ink hover:border-sky-accent"
          >
            Retry
          </button>
        </div>
      ) : null}

      <div data-testid="weather-sync-status" aria-live="polite" className="space-y-1">
        {sync && active ? (
          <>
            <progress
              aria-label="Weather fetch progress"
              max={Math.max(1, sync.stages_total)}
              value={sync.stages_done}
              className="h-1.5 w-full"
            />
            <p className="text-ink-muted">
              {sync.stages_done} of {sync.stages_total} stages
            </p>
          </>
        ) : null}
        {sync?.status === "succeeded" ? <p className="text-ink-muted">Weather fetched.</p> : null}
      </div>

      {failure ? (
        <p role="alert" className="text-amber-accent">
          {failure}
        </p>
      ) : null}
      {startError ? (
        <p role="alert" className="text-amber-accent">
          {startError}
        </p>
      ) : null}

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

      {showNeedsSyncHint ? (
        <p className="text-ink-muted">
          {needsSyncCount === 1 ? "1 stage has" : `${needsSyncCount} stages have`} no weather yet or
          changed since the last fetch. Fetch weather to update.
        </p>
      ) : null}

      {showMissingHint ? (
        <p data-testid="weather-missing-hint" className="text-ink-muted">
          Weather metrics are selected but no weather is loaded. Fetch weather to fill them.
        </p>
      ) : null}

      <p className="text-ink-muted">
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
    </section>
  );
}
