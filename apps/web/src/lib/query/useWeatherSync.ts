import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { weatherQueryKey, weatherQueryOptions, weatherSyncQueryOptions } from "./weather-queries";

/**
 * Loads Activity Weather and the Weather Sync status for the editor and reloads the weather
 * once a sync has finished (succeeded or failed). It lives on the editor page, not in the
 * HUD tab, so polling and the reload continue whichever tab is open. It takes no playback
 * state, so it stays off the 60 Hz path.
 */
export function useWeatherSync(projectId: string, enabled: boolean) {
  const queryClient = useQueryClient();
  const weatherQuery = useQuery(weatherQueryOptions(projectId, enabled));
  const syncQuery = useQuery(weatherSyncQueryOptions(projectId, enabled));

  const sync = syncQuery.data?.sync ?? null;
  const handledRef = useRef<string | null>(null);
  const seenActiveRef = useRef<Set<string>>(new Set());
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
    void queryClient.invalidateQueries({ queryKey: weatherQueryKey(projectId) });
  }, [sync, weatherPending, weatherUpdatedAt, projectId, queryClient]);

  return { weatherQuery, syncQuery };
}
