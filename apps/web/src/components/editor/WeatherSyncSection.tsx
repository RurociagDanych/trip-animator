import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CloudSun } from "lucide-react";
import { useEffect, useRef } from "react";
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

export const WEATHER_SYNC_POLL_MS = 2000;
const VISUAL_CROSSING_URL = "https://www.visualcrossing.com/";

const SKIP_REASON_TEXT: Record<WeatherSkipReason, string> = {
  no_data: "no timestamps or GPS",
  too_long: "longer than 14 days",
  unreadable: "track could not be read",
};

export interface WeatherSyncSectionProps {
  projectId: string;
  stages: readonly { id: string; name: string }[];
  panels: readonly Pick<StatisticsPanelConfig, "metrics">[];
}

function isActive(sync: WeatherSyncOut | null | undefined): boolean {
  return sync?.status === "queued" || sync?.status === "running";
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
    return "The daily weather quota is used up. Try again tomorrow; weather already fetched is kept.";
  }
  return "The weather provider returned an error. Try again later; weather already fetched is kept.";
}

/** Weather Sync controls of the HUD tab; polling stays here, away from 60 Hz playback state. */
export function WeatherSyncSection({ projectId, stages, panels }: WeatherSyncSectionProps) {
  const queryClient = useQueryClient();
  const syncKey = ["projects", projectId, "weather-sync"] as const;

  const syncQuery = useQuery<WeatherSyncStateOut>({
    queryKey: syncKey,
    queryFn: ({ signal }) => weatherApi.getSync(projectId, signal),
    refetchInterval: (query) => (isActive(query.state.data?.sync) ? WEATHER_SYNC_POLL_MS : false),
    retry: false,
  });
  const weatherQuery = useQuery<ActivityWeatherOut>({
    queryKey: ["projects", projectId, "weather"],
    queryFn: ({ signal }) => weatherApi.get(projectId, signal),
    retry: false,
  });

  const startMutation = useMutation<WeatherSyncOut, Error>({
    mutationFn: () => weatherApi.startSync(projectId),
    onSuccess: (sync) => {
      queryClient.setQueryData<WeatherSyncStateOut>(syncKey, { weather_available: true, sync });
    },
  });

  const sync = syncQuery.data?.sync ?? null;
  const active = isActive(sync);
  const previousStatus = useRef<WeatherSyncOut["status"] | null>(null);

  useEffect(() => {
    const status = sync?.status ?? null;
    const wasActive = previousStatus.current === "queued" || previousStatus.current === "running";
    previousStatus.current = status;
    if (wasActive && (status === "succeeded" || status === "failed")) {
      void queryClient.invalidateQueries({ queryKey: ["projects", projectId, "weather"] });
    }
  }, [sync?.status, projectId, queryClient]);

  const available = syncQuery.data?.weather_available === true;
  const statusKnown = syncQuery.data !== undefined;
  const weather = weatherQuery.data;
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

  const showMissingHint =
    usesWeatherMetric(panels) && weatherQuery.isSuccess && !hasLoadedWeather(weather);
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
      {syncQuery.isError ? (
        <p className="text-ink-muted">The weather status could not be loaded.</p>
      ) : null}

      {sync && active ? (
        <div className="space-y-1">
          <progress
            role="progressbar"
            aria-label="Weather fetch progress"
            aria-valuemin={0}
            aria-valuemax={sync.stages_total}
            aria-valuenow={sync.stages_done}
            max={Math.max(1, sync.stages_total)}
            value={sync.stages_done}
            className="h-1.5 w-full"
          />
          <p className="text-ink-muted">
            {sync.stages_done} of {sync.stages_total} stages
          </p>
        </div>
      ) : null}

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

      {needsSyncCount > 0 && !active ? (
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
