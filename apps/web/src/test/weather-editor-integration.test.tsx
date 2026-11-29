import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { clearCsrfToken } from "../lib/api/client";
import { createDefaultRenderSpecV2, type ProjectDetailOut } from "../lib/api/types";
import { useEditorStore } from "../lib/state/editor-store";
import { createAppRouter } from "../router";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const STAGE = {
  id: "stage-1",
  project_id: "proj-1",
  source_type: "gpx",
  activity_type: "cycling",
  external_source_id: null,
  strava_activity_id: null,
  name: "Day 1 Climb",
  stage_order: 0,
  day_index: 1,
  trim_start_s: null,
  trim_end_s: null,
  started_at: "2001-06-14T08:00:00Z",
  point_count: 10,
  distance_m: 20_000,
  elevation_gain_m: 900,
  elevation_loss_m: 200,
  moving_seconds: 3600,
  elapsed_seconds: 3800,
  has_timestamps: true,
  min_lat: 0.2173,
  max_lat: 0.3128,
  min_lon: 0.4512,
  max_lon: 0.5897,
  warnings: [],
  created_at: "2001-06-14T08:00:00Z",
};

const PROJECT: ProjectDetailOut = {
  id: "proj-1",
  title: "Fictional Meridian Loop",
  revision: 3,
  stage_count: 1,
  total_distance_m: 20_000,
  settings: createDefaultRenderSpecV2(),
  created_at: "2001-06-14T08:00:00Z",
  updated_at: "2001-06-14T08:00:00Z",
  stages: [STAGE],
} as ProjectDetailOut;

describe("Activity Weather in the editor", () => {
  beforeEach(() => {
    clearCsrfToken();
    useEditorStore.getState().resetEditor();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reloads the weather after a stage mutation", async () => {
    let weatherRequests = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse({
          user: { id: "u1", email: "dev@trip.local", display_name: "Dev", strava_connected: false },
          csrf_token: "csrf-weather",
          dev_auth_enabled: true,
        });
      }
      if (url.endsWith("/api/v1/projects/proj-1") && method === "GET") {
        return jsonResponse(PROJECT);
      }
      if (url.endsWith("/api/v1/projects/proj-1/weather")) {
        weatherRequests += 1;
        return jsonResponse({ project_id: "proj-1", stages: [] });
      }
      if (url.endsWith("/api/v1/projects/proj-1/weather-sync")) {
        return jsonResponse({ weather_available: true, sync: null });
      }
      if (url.includes("/stages/stage-1") && method === "PATCH") {
        return jsonResponse({ ...STAGE, activity_type: "hiking" });
      }
      if (url.includes("/telemetry/chart")) {
        return jsonResponse({ project_id: "proj-1", total_distance_m: 20_000, points: [] });
      }
      return jsonResponse([], 200);
    });

    const router = createAppRouter(createMemoryHistory({ initialEntries: ["/projects/proj-1"] }));
    const queryClient = new QueryClient({ defaultOptions: { queries: { retryDelay: 1 } } });
    render(<App router={router} queryClient={queryClient} />);

    expect(await screen.findByText("Day 1 Climb")).toBeInTheDocument();
    await waitFor(() => expect(weatherRequests).toBe(1));

    fireEvent.click(screen.getByRole("button", { name: "Hiking / Trekking" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply stage changes" }));
    await waitFor(() => expect(weatherRequests).toBe(2));
  });
});
