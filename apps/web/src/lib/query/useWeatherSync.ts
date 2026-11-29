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
  const weatherUpdatedAt = weatherQuery.dataUpdatedAt;
  const weatherPending = weatherQuery.isPending;

  useEffect(() => {
    if (!sync || (sync.status !== "succeeded" && sync.status !== "failed")) {
      return;
    }
    const handledKey = `${sync.id}:${sync.status}:${sync.finished_at ?? ""}`;
    if (handledRef.current === handledKey) {
      return;
    }
    handledRef.current = handledKey;
    const finishedMs = sync.finished_at ? Date.parse(sync.finished_at) : Number.POSITIVE_INFINITY;
    // Weather fetched after the sync finished, or still on its first load, already reflects it.
    if (weatherPending || (Number.isFinite(finishedMs) && finishedMs <= weatherUpdatedAt)) {
      return;
    }
    void queryClient.invalidateQueries({ queryKey: weatherQueryKey(projectId) });
  }, [sync, weatherPending, weatherUpdatedAt, projectId, queryClient]);

  return { weatherQuery, syncQuery };
}
