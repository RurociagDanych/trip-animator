import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef } from "react";
import { ApiError } from "../api/client";
import { weatherApi } from "../api/endpoints";
import type { ActivityWeatherOut, WeatherSyncOut, WeatherSyncStateOut } from "../api/types";
import {
  isWeatherSyncActive,
  weatherQueryKey,
  weatherQueryOptions,
  weatherSyncQueryKey,
  weatherSyncQueryOptions,
} from "./weather-queries";

/** Weather state the editor page loads and polls; the inspector only renders it. */
export interface WeatherSyncViewState {
  /** Weather Sync status as loaded and polled by the editor page. */
  syncState: WeatherSyncStateOut | undefined;
  /** True when the last status request failed for good. */
  syncFailed: boolean;
  onRetrySync: () => void;
  weather: ActivityWeatherOut | undefined;
  /** True once the Activity Weather request has succeeded. */
  weatherLoaded: boolean;
  /** True while Activity Weather is being loaded or reloaded. */
  weatherReloading: boolean;
  /** True while a request to start a Weather Sync is in flight. */
  starting: boolean;
  /** True when the last request to start a Weather Sync was rejected. */
  startFailed: boolean;
  /** Message to show when the last start request was rejected as rate limited, else null. */
  startLimitMessage: string | null;
  /** Starts a Weather Sync now, for the Retry link. */
  onRetryFetch: () => void;
}

const RATE_LIMIT_FALLBACK = "Weather requests are limited, try again later";

export interface WeatherAutoStartOptions {
  /** True when an enabled Statistics Panel uses a weather metric. */
  weatherSelected: boolean;
  /** Changes whenever a stage is added, removed, reordered or trimmed. */
  stagesKey: string;
}

/**
 * Loads Activity Weather and the Weather Sync status for the editor, starts a sync when a
 * selected weather metric has stages without weather, and reloads the weather once a sync
 * has finished (succeeded or failed). It lives on the editor page, not in the HUD tab, so
 * polling and the reload continue whichever tab is open. It takes no playback state, so it
 * stays off the 60 Hz path.
 *
 * The editor starts at most one sync per `stagesKey` within one visit to the page: a failed,
 * rejected or partial sync is not retried automatically, and the same guard stops a double
 * effect under React strict mode. The guard is not kept across visits, so opening the editor
 * again can start one more sync. When a sync finishes, whether it was seen active or loaded
 * already finished, no start is considered until the weather reload that follows has
 * completed.
 */
export function useWeatherSync(
  projectId: string,
  enabled: boolean,
  { weatherSelected, stagesKey }: WeatherAutoStartOptions,
) {
  const queryClient = useQueryClient();
  const weatherQuery = useQuery(weatherQueryOptions(projectId, enabled));
  const syncQuery = useQuery(weatherSyncQueryOptions(projectId, enabled));

  const sync = syncQuery.data?.sync ?? null;
  const handledRef = useRef<string | null>(null);
  const seenActiveRef = useRef<Set<string>>(new Set());
  const reloadBaselineRef = useRef<number | null>(null);
  const weatherUpdatedAt = weatherQuery.dataUpdatedAt;
  const weatherPending = weatherQuery.isPending;

  useEffect(() => {
    if (!sync) {
      return;
    }
    if (sync.status === "queued" || sync.status === "running") {
      seenActiveRef.current.add(sync.id);
      return;
    }
    const handledKey = `${sync.id}:${sync.status}:${sync.finished_at ?? ""}`;
    if (handledRef.current === handledKey) {
      return;
    }
    // A sync seen while active wrote to the cache after any weather loaded before it, so
    // reload without comparing the server's finished_at with the browser clock.
    if (seenActiveRef.current.has(sync.id)) {
      handledRef.current = handledKey;
      reloadBaselineRef.current = weatherUpdatedAt;
      void queryClient.invalidateQueries({ queryKey: weatherQueryKey(projectId) });
      return;
    }
    // Wait for the first weather load to settle, so it is compared instead of skipped.
    if (weatherPending) {
      return;
    }
    handledRef.current = handledKey;
    const finishedMs = sync.finished_at ? Date.parse(sync.finished_at) : Number.POSITIVE_INFINITY;
    if (Number.isFinite(finishedMs) && finishedMs <= weatherUpdatedAt) {
      return;
    }
    reloadBaselineRef.current = weatherUpdatedAt;
    void queryClient.invalidateQueries({ queryKey: weatherQueryKey(projectId) });
  }, [sync, weatherPending, weatherUpdatedAt, projectId, queryClient]);

  const syncIdRef = useRef<string | null>(null);
  const failedAtSyncIdRef = useRef<string | null>(null);
  useEffect(() => {
    syncIdRef.current = sync?.id ?? null;
  }, [sync?.id]);

  const startMutation = useMutation<WeatherSyncOut, Error>({
    mutationFn: () => weatherApi.startSync(projectId),
    onError: () => {
      failedAtSyncIdRef.current = syncIdRef.current;
    },
    onSuccess: (started) => {
      queryClient.setQueryData<WeatherSyncStateOut>(weatherSyncQueryKey(projectId), {
        weather_available: true,
        sync: started,
      });
    },
  });
  const startSync = startMutation.mutate;
  const resetStart = startMutation.reset;
  const startPending = startMutation.isPending;
  const startFailed = startMutation.isError;

  useEffect(() => {
    if (startFailed && sync?.status === "succeeded" && sync.id !== failedAtSyncIdRef.current) {
      resetStart();
    }
  }, [startFailed, sync, resetStart]);

  const attemptedKeyRef = useRef<string | null>(null);
  const available = syncQuery.data?.weather_available === true;
  const syncLoaded = syncQuery.data !== undefined;
  const syncActive = isWeatherSyncActive(sync);
  const syncFailed = sync?.status === "failed";
  const weatherReady = weatherQuery.isSuccess && !weatherQuery.isFetching;
  const weatherStages = weatherQuery.data?.stages;
  const needsSync =
    weatherReady && Array.isArray(weatherStages) && weatherStages.some((s) => s.state === "needs_sync");

  useEffect(() => {
    if (!enabled || !weatherSelected || !syncLoaded || !weatherReady) {
      return;
    }
    const baseline = reloadBaselineRef.current;
    if (baseline !== null) {
      if (weatherUpdatedAt <= baseline) {
        return;
      }
      reloadBaselineRef.current = null;
    }
    // A sync that failed in an earlier session counts as the attempt for the stages as loaded.
    if (attemptedKeyRef.current === null && syncFailed) {
      attemptedKeyRef.current = stagesKey;
    }
    if (!available || syncActive || startPending || !needsSync) {
      return;
    }
    if (attemptedKeyRef.current === stagesKey) {
      return;
    }
    attemptedKeyRef.current = stagesKey;
    startSync();
  }, [
    enabled,
    weatherSelected,
    syncLoaded,
    weatherReady,
    syncFailed,
    available,
    syncActive,
    startPending,
    needsSync,
    stagesKey,
    startSync,
    weatherUpdatedAt,
  ]);

  const refetchSync = syncQuery.refetch;
  const retryFetch = useCallback(() => {
    attemptedKeyRef.current = stagesKey;
    startSync();
  }, [stagesKey, startSync]);

  const viewState = useMemo<WeatherSyncViewState>(
    () => ({
      syncState: syncQuery.data,
      syncFailed: syncQuery.isError,
      onRetrySync: () => {
        void refetchSync();
      },
      weather: weatherQuery.data,
      weatherLoaded: weatherQuery.isSuccess,
      weatherReloading: weatherQuery.isFetching,
      starting: startPending,
      startFailed,
      startLimitMessage:
        startFailed && startMutation.error instanceof ApiError && startMutation.error.status === 429
          ? startMutation.error.message || RATE_LIMIT_FALLBACK
          : null,
      onRetryFetch: retryFetch,
    }),
    [
      syncQuery.data,
      syncQuery.isError,
      refetchSync,
      weatherQuery.data,
      weatherQuery.isSuccess,
      weatherQuery.isFetching,
      startPending,
      startFailed,
      startMutation.error,
      retryFetch,
    ],
  );

  return { weatherQuery, syncQuery, viewState };
}
