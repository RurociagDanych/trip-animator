import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import { createAppRouter } from "../router";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const START_MS = Date.parse("2001-06-14T08:00:00Z");

function mockShare(options: { metrics: string[]; enabled?: boolean; weatherStatus?: number }) {
  const spec = createDefaultRenderSpecV2();
  spec.statistics_panels[0]!.enabled = options.enabled ?? true;
  spec.statistics_panels[0]!.metrics = options.metrics as never;
  const requested: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    requested.push(url);
    if (url.includes("/api/v1/share/wx-slug/weather")) {
      if (options.weatherStatus && options.weatherStatus !== 200) {
        return jsonResponse({ detail: "boom" }, options.weatherStatus);
      }
      return jsonResponse({
        project_id: "p-1",
        stages: [
          {
            stage_id: "s-1",
            state: "ready",
            skip_reason: null,
            samples: [0, 1].map((h) => ({
              hour_utc: new Date(START_MS + h * 3_600_000).toISOString().replace(".000", ""),
              temperature_c: 8,
              wind_speed_kmh: 12,
              wind_direction_deg: 270,
              precipitation_mm: 0,
              condition: "Clear",
              icon: "clear-day",
              provider: "fake",
            })),
          },
        ],
      });
    }
    if (url.includes("/api/v1/share/wx-slug/timeline")) {
      return jsonResponse({
        project_id: "p-1",
        stages: [
          {
            stage_id: "s-1",
            stage_order: 0,
            points: [
              { cum_dist_m: 0, ts_ms: START_MS },
              { cum_dist_m: 1000, ts_ms: START_MS + 1_800_000 },
            ],
          },
        ],
      });
    }
    if (url.includes("/api/v1/share/wx-slug/chart")) {
      return jsonResponse({ project_id: "p-1", total_distance_m: 1000, points: [] });
    }
    if (url.includes("/api/v1/share/wx-slug/stages/")) {
      return jsonResponse({
        type: "Feature",
        id: "s-1",
        geometry: {
          type: "MultiLineString",
          coordinates: [
            [
              [0.4512, 0.2173],
              [0.5325, 0.2537],
            ],
          ],
        },
        properties: {
          lod: "medium",
          point_count: 2,
          original_point_count: 2,
          segment_count: 1,
          bbox: [0.4512, 0.2173, 0.5325, 0.2537],
          crosses_antimeridian: false,
          stage_id: "s-1",
          name: "Day 1",
          day_index: 1,
          stage_order: 0,
          source_type: "gpx",
          activity_type: "cycling",
          distance_m: 1000,
          elevation_gain_m: 50,
        },
      });
    }
    if (url.includes("/api/v1/share/wx-slug")) {
      return jsonResponse({
        id: "p-1",
        title: "Shared Weather Trip",
        stage_count: 1,
        total_distance_m: 1000,
        settings: spec,
        has_rendered_video: false,
        stages: [
          {
            id: "s-1",
            name: "Day 1",
            day_index: 1,
            stage_order: 0,
            source_type: "gpx",
            activity_type: "cycling",
            distance_m: 1000,
            elevation_gain_m: 50,
            moving_seconds: 1800,
            elapsed_seconds: 1800,
            has_timestamps: true,
            started_at: "2001-06-14T08:00:00Z",
            trim_start_s: null,
            trim_end_s: null,
            point_count: 2,
          },
        ],
      });
    }
    return jsonResponse({});
  });
  return requested;
}

function renderShare() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(<App router={createAppRouter(createMemoryHistory({ initialEntries: ["/share/wx-slug"] }))} queryClient={queryClient} />);
}

describe("ShareViewPage Activity Weather", () => {
  afterEach(() => {
    window.history.replaceState({}, "", "/");
    cleanup();
    vi.restoreAllMocks();
  });

  it("loads the shared weather into the statistics panel and credits Visual Crossing", async () => {
    const requested = mockShare({ metrics: ["weather-temperature"] });

    renderShare();

    expect(await screen.findByText("Shared Weather Trip")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("statistics-hud")).toHaveTextContent("8°C"));
    expect(requested.some((url) => url.endsWith("/api/v1/share/wx-slug/weather"))).toBe(true);
    const link = screen.getByRole("link", { name: "Visual Crossing" });
    expect(link).toHaveAttribute("href", "https://www.visualcrossing.com/");
    expect(link.parentElement).toHaveTextContent("Weather Data Provided by Visual Crossing");
  });

  it("neither requests weather nor shows the credit when no panel uses a weather metric", async () => {
    const requested = mockShare({ metrics: ["speed"] });

    renderShare();

    expect(await screen.findByText("Shared Weather Trip")).toBeInTheDocument();
    expect(requested.some((url) => url.includes("/weather"))).toBe(false);
    expect(screen.queryByRole("link", { name: "Visual Crossing" })).toBeNull();
  });

  it("neither requests weather nor shows the credit when the weather panel is disabled", async () => {
    const requested = mockShare({ metrics: ["weather-temperature"], enabled: false });

    renderShare();

    expect(await screen.findByText("Shared Weather Trip")).toBeInTheDocument();
    expect(requested.some((url) => url.includes("/weather"))).toBe(false);
    expect(screen.queryByRole("link", { name: "Visual Crossing" })).toBeNull();
  });

  it("still plays the film with placeholders when the weather request fails", async () => {
    const requested = mockShare({ metrics: ["weather-temperature"], weatherStatus: 500 });

    renderShare();

    expect(await screen.findByText("Shared Weather Trip")).toBeInTheDocument();
    await waitFor(() =>
      expect(requested.some((url) => url.endsWith("/api/v1/share/wx-slug/weather"))).toBe(true),
    );
    await waitFor(() => expect(screen.getByTestId("statistics-hud")).toHaveTextContent("--°C"));
    expect(screen.getByRole("link", { name: "Visual Crossing" })).toBeInTheDocument();
  });

  it("shows the credit in the embedded player too", async () => {
    mockShare({ metrics: ["weather-temperature"] });

    window.history.replaceState({}, "", "/share/wx-slug?embed=1");
    renderShare();

    expect(await screen.findByTestId("share-embed-shell")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Visual Crossing" })).toBeInTheDocument();
  });
});
