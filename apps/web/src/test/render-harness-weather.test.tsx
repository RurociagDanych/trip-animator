import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import {
  createDefaultRenderSpecV2,
  type ActivityWeatherOut,
  type RenderManifest,
} from "../lib/api/types";
import { createAppRouter } from "../router";

const WEATHER: ActivityWeatherOut = {
  project_id: "proj-1",
  stages: [
    {
      stage_id: "stage-1",
      state: "ready",
      skip_reason: null,
      samples: ["2040-04-12T08:00:00Z", "2040-04-12T09:00:00Z"].map((hour) => ({
        hour_utc: hour,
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
};

function manifest(overrides: Partial<RenderManifest> = {}): RenderManifest {
  const spec = createDefaultRenderSpecV2();
  spec.resolution = "1080x1080";
  spec.duration_seconds = 5;
  spec.intro_hold_seconds = 0;
  spec.outro_hold_seconds = 0;
  spec.is_preview = false;
  spec.statistics_panels[0]!.enabled = true;
  spec.statistics_panels[0]!.metrics = ["weather-temperature", "weather-wind"];
  return {
    job_id: "job-weather",
    project_id: "proj-1",
    project_title: "Weather Render",
    spec,
    width: 1080,
    height: 1080,
    fps: 30,
    duration_s: 5,
    total_frames: 150,
    is_preview: false,
    stages: [
      {
        id: "stage-1",
        name: "Fictional Equatorial Trail",
        day_index: 1,
        stage_order: 0,
        activity_type: "hiking",
        color: "#38bdf8",
        transition: "bed",
        distance_m: 10_000,
        elevation_gain_m: 500,
        moving_seconds: 1800,
        elapsed_seconds: 1800,
        has_timestamps: true,
        points: [
          {
            lat: 0.2925,
            lon: 0.4512,
            lon_unwrapped: 0.4512,
            elev_m: 1500,
            cum_dist_m: 0,
            speed_mps: 5,
            grade_pct: 3,
            elapsed_s: 0,
            ts_utc: "2040-04-12T08:00:00Z",
            segment_idx: 0,
          },
          {
            lat: 0.3128,
            lon: 0.5608,
            lon_unwrapped: 0.5608,
            elev_m: 2000,
            cum_dist_m: 10_000,
            speed_mps: 5,
            grade_pct: 5,
            elapsed_s: 1800,
            ts_utc: "2040-04-12T08:30:00Z",
            segment_idx: 0,
          },
        ],
      },
    ],
    ...overrides,
  };
}

async function renderAtLastFrame(m: RenderManifest) {
  window.__TRIP_RENDER_MANIFEST__ = m;
  const router = createAppRouter(createMemoryHistory({ initialEntries: ["/render/job-weather"] }));
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<App router={router} queryClient={queryClient} />);
  await screen.findByTestId("render-harness-root");
  const renderer = window.__TRIP_RENDERER__;
  await renderer!.ready;
  await act(async () => {
    await renderer!.setFrame(149);
  });
  return screen.getByTestId("statistics-hud");
}

describe("render route Activity Weather", () => {
  afterEach(() => {
    delete window.__TRIP_RENDER_MANIFEST__;
    delete window.__TRIP_RENDERER__;
    vi.restoreAllMocks();
  });

  it("feeds the pinned manifest weather to the statistics panel", async () => {
    const hud = await renderAtLastFrame(manifest({ activity_weather: WEATHER }));

    expect(hud).toHaveTextContent("8°C");
    expect(hud).toHaveTextContent("12.0 km/h");
    expect(screen.getByTestId("hud-weather-caption")).toHaveTextContent(
      "Weather data: Visual Crossing",
    );
  });

  it("shows placeholders when the manifest carries no weather", async () => {
    const hud = await renderAtLastFrame(manifest());

    expect(hud).toHaveTextContent("--°C");
  });

  it("makes no weather request while rendering", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");

    await renderAtLastFrame(manifest({ activity_weather: WEATHER }));

    const urls = fetchSpy.mock.calls.map(([input]) => String(input instanceof Request ? input.url : input));
    expect(urls.filter((url) => /weather/i.test(url))).toEqual([]);
  });
});
