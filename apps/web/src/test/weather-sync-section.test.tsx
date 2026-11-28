import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WeatherSyncSection } from "../components/editor/WeatherSyncSection";
import { ApiError } from "../lib/api/client";
import { weatherApi } from "../lib/api/endpoints";
import {
  type ActivityWeatherOut,
  createDefaultStatisticsPanelConfig,
  type StatisticMetric,
  type WeatherSyncOut,
  type WeatherSyncStateOut,
} from "../lib/api/types";

const STAGES = [
  { id: "s-1", name: "Fictional Meridian Stage" },
  { id: "s-2", name: "Second Fictional Stage" },
  { id: "s-3", name: "Third Fictional Stage" },
];

function makeSync(patch: Partial<WeatherSyncOut> = {}): WeatherSyncOut {
  return {
    id: "sync-1",
    project_id: "proj-1",
    status: "queued",
    stages_total: 3,
    stages_done: 0,
    skipped_stage_ids: [],
    error_code: null,
    created_at: "2040-07-01T08:00:00Z",
    started_at: null,
    finished_at: null,
    ...patch,
  };
}

function syncState(sync: WeatherSyncOut | null, available = true): WeatherSyncStateOut {
  return { weather_available: available, sync };
}

const EMPTY_WEATHER: ActivityWeatherOut = { project_id: "proj-1", stages: [] };

const LOADED_WEATHER: ActivityWeatherOut = {
  project_id: "proj-1",
  stages: [
    {
      stage_id: "s-1",
      state: "ready",
      skip_reason: null,
      samples: [
        {
          hour_utc: "2040-07-01T08:00:00Z",
          temperature_c: 12,
          wind_speed_kmh: 10,
          wind_direction_deg: 90,
          precipitation_mm: 0,
          condition: "Clear",
          icon: "clear-day",
          provider: "visual-crossing",
        },
      ],
    },
  ],
};

function renderSection(metrics: StatisticMetric[] = ["speed"]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const panels = [{ ...createDefaultStatisticsPanelConfig(), metrics }];
  const view = render(
    <QueryClientProvider client={client}>
      <WeatherSyncSection projectId="proj-1" stages={STAGES} panels={panels} />
    </QueryClientProvider>,
  );
  return { client, ...view };
}

describe("WeatherSyncSection", () => {
  beforeEach(() => {
    vi.spyOn(weatherApi, "get").mockResolvedValue(EMPTY_WEATHER);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("disables the button with an explanation when the provider is not configured", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null, false));
    renderSection();
    const button = await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(button).toBeDisabled());
    expect(screen.getByText(/not configured on this server/i)).toBeInTheDocument();
  });

  it("starts a sync, polls every 2 seconds with progress and reloads the weather when it succeeds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    const startSync = vi.spyOn(weatherApi, "startSync").mockResolvedValue(makeSync());
    renderSection();

    const button = await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(button).toBeEnabled());
    const weatherCallsBefore = vi.mocked(weatherApi.get).mock.calls.length;

    getSync.mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    fireEvent.click(button);
    await waitFor(() => expect(startSync).toHaveBeenCalledWith("proj-1"));
    expect(startSync).toHaveBeenCalledTimes(1);

    const callsAfterStart = getSync.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(getSync.mock.calls.length).toBeGreaterThan(callsAfterStart);
    await waitFor(() => expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "1"));
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuemax", "3");
    expect(screen.getByText("1 of 3 stages")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /fetching weather/i })).toBeDisabled();

    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    await waitFor(() =>
      expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThan(weatherCallsBefore),
    );
    await waitFor(() => expect(screen.getByRole("button", { name: "Fetch weather" })).toBeEnabled());
    expect(screen.queryByRole("progressbar")).toBeNull();

    const settledCalls = getSync.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(getSync.mock.calls.length).toBe(settledCalls);
  });

  it("resumes polling for a sync that is already running when the editor opens", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 2 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("2 of 3 stages")).toBeInTheDocument());
    const calls = getSync.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(getSync.mock.calls.length).toBeGreaterThan(calls);
  });

  it("explains an exhausted quota", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "quota_exhausted", stages_done: 1 })),
    );
    renderSection();
    expect(await screen.findByRole("alert")).toHaveTextContent(/try again tomorrow/i);
    expect(screen.getByRole("button", { name: "Fetch weather" })).toBeEnabled();
  });

  it("explains a provider error", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "provider_error" })),
    );
    renderSection();
    expect(await screen.findByRole("alert")).toHaveTextContent(/provider/i);
  });

  it("shows the server message when the sync cannot be started", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.spyOn(weatherApi, "startSync").mockRejectedValue(
      new ApiError(429, "HTTP_429", "Too many weather syncs, slow down"),
    );
    renderSection();
    const button = await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many weather syncs, slow down");
  });

  it("warns about skipped stages by name with their reason", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 1, skipped_stage_ids: ["s-2", "s-3"] })),
    );
    vi.mocked(weatherApi.get).mockResolvedValue({
      project_id: "proj-1",
      stages: [
        ...LOADED_WEATHER.stages,
        { stage_id: "s-2", state: "skipped", skip_reason: "no_data", samples: [] },
        { stage_id: "s-3", state: "skipped", skip_reason: "too_long", samples: [] },
      ],
    });
    renderSection();
    const warning = await screen.findByTestId("weather-skipped-warning");
    expect(warning).toHaveTextContent("Second Fictional Stage");
    expect(warning).toHaveTextContent(/no timestamps or GPS/i);
    expect(warning).toHaveTextContent("Third Fictional Stage");
    expect(warning).toHaveTextContent(/longer than 14 days/i);
    expect(warning).not.toHaveTextContent("Fictional Meridian Stage");
  });

  it("hints to fetch weather when weather metrics are selected and none is loaded", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    renderSection(["speed", "weather-temperature"]);
    expect(await screen.findByTestId("weather-missing-hint")).toHaveTextContent(/fetch weather/i);
  });

  it("shows no hint without weather metrics or when weather is loaded", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    const first = renderSection(["speed"]);
    await screen.findByRole("button", { name: "Fetch weather" });
    expect(screen.queryByTestId("weather-missing-hint")).toBeNull();
    first.unmount();

    vi.mocked(weatherApi.get).mockResolvedValue(LOADED_WEATHER);
    renderSection(["weather-wind"]);
    await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(weatherApi.get).toHaveBeenCalled());
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("weather-missing-hint")).toBeNull();
  });

  it("credits Visual Crossing with a link", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    renderSection();
    const link = await screen.findByRole("link", { name: "Visual Crossing" });
    expect(link).toHaveAttribute("href", "https://www.visualcrossing.com/");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
    expect(link.parentElement).toHaveTextContent("Weather Data Provided by Visual Crossing");
  });
});
