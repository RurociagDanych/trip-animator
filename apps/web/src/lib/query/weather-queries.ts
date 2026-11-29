import { queryOptions } from "@tanstack/react-query";
import { ApiError } from "../api/client";
import { weatherApi } from "../api/endpoints";
import type { WeatherSyncOut } from "../api/types";

export const WEATHER_SYNC_POLL_MS = 2000;
const SYNC_MAX_RETRIES = 3;
const SYNC_RETRY_BASE_MS = 1000;
const SYNC_RETRY_MAX_MS = 8000;

/** True while a Weather Sync is queued or running on the server. */
export function isWeatherSyncActive(sync: WeatherSyncOut | null | undefined): boolean {
  return sync?.status === "queued" || sync?.status === "running";
}

/** Query key of the Activity Weather of a project. */
export function weatherQueryKey(projectId: string) {
  return ["projects", projectId, "weather"] as const;
}

/** Query key of the Weather Sync status of a project. */
export function weatherSyncQueryKey(projectId: string) {
  return ["projects", projectId, "weather-sync"] as const;
}

/** Activity Weather of a project. Not retried: it reloads after the next sync or stage change. */
export function weatherQueryOptions(projectId: string, enabled = true) {
  return queryOptions({
    queryKey: weatherQueryKey(projectId),
    queryFn: ({ signal }) => weatherApi.get(projectId, signal),
    enabled,
    retry: false,
  });
}

/**
 * Weather Sync status, polled every two seconds while a sync is active. A status request
 * is retried with exponential backoff (1 s, 2 s, 4 s) and polling stops once it has failed
 * for good, so a lost session or a deleted project does not poll forever. Client errors are
 * not retried, except 408 and 429, which are transient. The user restarts polling with a manual refetch.
 */
export function weatherSyncQueryOptions(projectId: string, enabled = true) {
  return queryOptions({
    queryKey: weatherSyncQueryKey(projectId),
    queryFn: ({ signal }) => weatherApi.getSync(projectId, signal),
    enabled,
    retry: (failureCount, error) =>
      failureCount < SYNC_MAX_RETRIES &&
      !(
        error instanceof ApiError &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 408 &&
        error.status !== 429
      ),
    retryDelay: (failureCount) =>
      Math.min(SYNC_RETRY_BASE_MS * 2 ** failureCount, SYNC_RETRY_MAX_MS),
    refetchInterval: (query) =>
      query.state.status !== "error" && isWeatherSyncActive(query.state.data?.sync)
        ? WEATHER_SYNC_POLL_MS
        : false,
  });
}
