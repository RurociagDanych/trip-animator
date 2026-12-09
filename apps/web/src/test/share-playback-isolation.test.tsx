import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import { createAppRouter } from "../router";
import { type FakeRaf, installFakeRaf } from "./fake-raf";

const renderCounts = vi.hoisted(() => ({ shellItinerary: 0, canvas: 0 }));

vi.mock("../components/icons", async () => {
  const actual = await vi.importActual<{
    ActivityIcon: ComponentType<Record<string, unknown>>;
  }>("../components/icons");
  return {
    ...actual,
    ActivityIcon: (props: Record<string, unknown>) => {
      renderCounts.shellItinerary += 1;
      return <actual.ActivityIcon {...props} />;
    },
  };
});

vi.mock("../components/stage/TripStageCanvas", () => ({
  TripStageCanvas: (props: { progressRatio: number }) => {
    renderCounts.canvas += 1;
    return <div data-testid="canvas-progress">{props.progressRatio.toFixed(4)}</div>;
  },
}));

vi.mock("../components/charts/TelemetryChart", () => ({ TelemetryChart: () => null }));

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const START_MS = Date.parse("2001-06-14T08:00:00Z");

function mockShare(options: { metrics: string[]; enabled?: boolean; weatherStatus?: number } = { metrics: [] }) {
  const spec = createDefaultRenderSpecV2();
  spec.intro_hold_seconds = 0;
  spec.outro_hold_seconds = 0;
  spec.statistics_panels[0]!.enabled = options.enabled ?? true;
  spec.statistics_panels[0]!.metrics = options.metrics as never;
  const requested: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    requested.push(url);
    if (url.includes("/api/v1/share/tick-slug/weather")) {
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
    if (url.includes("/api/v1/share/tick-slug/timeline")) {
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
    if (url.includes("/api/v1/share/tick-slug/chart")) {
      return jsonResponse({ project_id: "p-1", total_distance_m: 1000, points: [] });
    }
    if (url.includes("/api/v1/share/tick-slug/stages/")) {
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
    if (url.includes("/api/v1/share/tick-slug")) {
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
  render(
    <App
      router={createAppRouter(createMemoryHistory({ initialEntries: ["/share/tick-slug"] }))}
      queryClient={queryClient}
    />,
  );
}

describe("ShareViewPage playback isolation", () => {
  let raf: FakeRaf;

  beforeEach(() => {
    mockShare();
  });

  afterEach(() => {
    window.history.replaceState({}, "", "/");
    cleanup();
    raf?.restore();
    vi.restoreAllMocks();
  });

  it("does not re-render the page shell per frame while the canvas follows the playhead", async () => {
    renderShare();
    await screen.findByLabelText("Timeline scrubber");
    await waitFor(() => expect(screen.getByTestId("share-hero-kpis")).toBeInTheDocument());
    await new Promise((resolve) => setTimeout(resolve, 50));
    raf = installFakeRaf();

    fireEvent.click(screen.getByRole("button", { name: "Play preview" }));
    act(() => raf.step(16));
    const shellBefore = renderCounts.shellItinerary;
    const canvasBefore = renderCounts.canvas;
    for (let i = 0; i < 30; i++) {
      act(() => raf.step(16));
    }

    expect(renderCounts.shellItinerary).toBe(shellBefore);
    expect(renderCounts.canvas).toBeGreaterThan(canvasBefore);
    expect(Number(screen.getByTestId("canvas-progress").textContent)).toBeGreaterThan(0);
  });

  it("does not jump to the end after a long background gap", async () => {
    renderShare();
    await screen.findByLabelText("Timeline scrubber");
    await new Promise((resolve) => setTimeout(resolve, 50));
    raf = installFakeRaf();

    fireEvent.click(screen.getByRole("button", { name: "Play preview" }));
    act(() => raf.step(16));
    act(() => raf.step(600_000));

    expect(screen.getByRole("button", { name: "Pause preview" })).toBeInTheDocument();
    expect(Number(screen.getByTestId("canvas-progress").textContent)).toBeLessThan(0.2);
  });

  it("stops at the end once and flips the button back to Play", async () => {
    renderShare();
    const scrubber = await screen.findByLabelText("Timeline scrubber");
    await new Promise((resolve) => setTimeout(resolve, 50));
    raf = installFakeRaf();

    fireEvent.change(scrubber, { target: { value: "1000" } });
    fireEvent.click(screen.getByRole("button", { name: "Play preview" }));
    act(() => raf.step(100));

    expect(screen.getByRole("button", { name: "Play preview" })).toBeInTheDocument();
    expect(raf.pending()).toBe(0);
  });
});
