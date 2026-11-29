import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WeatherSyncSection } from "../components/editor/WeatherSyncSection";
import { useWeatherSync } from "../lib/query/useWeatherSync";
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

interface HostProps {
  showSection: boolean;
  metrics: StatisticMetric[];
}

function Host({ showSection, metrics }: HostProps) {
  const { weatherQuery, syncQuery } = useWeatherSync("proj-1", true);
  const panels = [{ ...createDefaultStatisticsPanelConfig(), metrics }];
  return showSection ? (
    <WeatherSyncSection
      projectId="proj-1"
      stages={STAGES}
      panels={panels}
      syncState={syncQuery.data}
      syncFailed={syncQuery.isError}
      onRetrySync={() => void syncQuery.refetch()}
      weather={weatherQuery.data}
      weatherLoaded={weatherQuery.isSuccess}
    />
  ) : (
    <p>Another tab</p>
  );
}

function renderSection(metrics: StatisticMetric[] = ["speed"]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <Host showSection metrics={metrics} />
    </QueryClientProvider>,
  );
  const setShowSection = (showSection: boolean) =>
    view.rerender(
      <QueryClientProvider client={client}>
        <Host showSection={showSection} metrics={metrics} />
      </QueryClientProvider>,
    );
  return { client, setShowSection, ...view };
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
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

  it("starts a sync, polls every 2 seconds with progress and reloads the weather into the consumer when it succeeds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    const startSync = vi.spyOn(weatherApi, "startSync").mockResolvedValue(makeSync());
    renderSection(["weather-temperature"]);

    const button = await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(button).toBeEnabled());
    expect(await screen.findByTestId("weather-missing-hint")).toBeInTheDocument();

    getSync.mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    fireEvent.click(button);
    await waitFor(() => expect(startSync).toHaveBeenCalledWith("proj-1"));
    expect(startSync).toHaveBeenCalledTimes(1);

    const callsAfterStart = getSync.mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(callsAfterStart);
    await waitFor(() => expect(screen.getByRole("progressbar")).toHaveAttribute("value", "1"));
    expect(screen.getByRole("progressbar")).not.toHaveAttribute("role");
    expect(screen.getByText("1 of 3 stages")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /fetching weather/i })).toBeDisabled();

    vi.mocked(weatherApi.get).mockResolvedValue(LOADED_WEATHER);
    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    await advance(2100);
    await waitFor(() => expect(screen.queryByTestId("weather-missing-hint")).toBeNull());
    await waitFor(() => expect(screen.getByRole("button", { name: "Fetch weather" })).toBeEnabled());
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByText("Weather fetched.")).toBeInTheDocument();

    const settledCalls = getSync.mock.calls.length;
    await advance(6000);
    expect(getSync.mock.calls.length).toBe(settledCalls);
  });

  it("announces progress and completion through a polite live region", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 2 })),
    );
    renderSection();
    const region = await screen.findByTestId("weather-sync-status");
    expect(region).toHaveAttribute("aria-live", "polite");
    await waitFor(() => expect(region).toHaveTextContent("2 of 3 stages"));
  });

  it("keeps polling and reloads the weather after the section is unmounted", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.spyOn(weatherApi, "startSync").mockResolvedValue(makeSync());
    const { setShowSection } = renderSection(["weather-temperature"]);

    const button = await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(button).toBeEnabled());
    getSync.mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole("button", { name: /fetching weather/i })).toBeDisabled());

    setShowSection(false);
    expect(screen.queryByRole("group", { name: "Weather" })).toBeNull();
    const callsAtUnmount = getSync.mock.calls.length;
    const weatherCallsAtUnmount = vi.mocked(weatherApi.get).mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(callsAtUnmount);

    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    await advance(2100);
    await waitFor(() =>
      expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThan(weatherCallsAtUnmount),
    );
  });

  it("reloads the weather after a failed sync too", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("1 of 3 stages")).toBeInTheDocument());
    const weatherCalls = vi.mocked(weatherApi.get).mock.calls.length;

    getSync.mockResolvedValue(
      syncState(
        makeSync({ status: "failed", error_code: "provider_error", finished_at: "2999-01-01T00:00:00Z" }),
      ),
    );
    await advance(2100);
    await waitFor(() => expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThan(weatherCalls));
  });

  it("reloads the weather when a sync seen running finishes, even with the browser clock ahead of the server", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("1 of 3 stages")).toBeInTheDocument());
    const weatherCalls = vi.mocked(weatherApi.get).mock.calls.length;

    getSync.mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3, finished_at: "2001-01-01T00:00:00Z" })),
    );
    await advance(2100);
    await waitFor(() => expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThan(weatherCalls));
  });

  it("reloads weather loaded before a sync that finished later, even when it was not polled", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3, finished_at: "2999-01-01T00:00:00Z" })),
    );
    renderSection();
    await waitFor(() => expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("does not reload weather that is newer than the last finished sync", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3, finished_at: "2001-01-01T00:00:00Z" })),
    );
    renderSection();
    await screen.findByText("Weather fetched.");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(vi.mocked(weatherApi.get)).toHaveBeenCalledTimes(1);
  });

  it("resumes polling for a sync that is already running when the editor opens", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 2 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("2 of 3 stages")).toBeInTheDocument());
    const calls = getSync.mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(calls);
  });

  it("stops polling after repeated status failures with growing delays and offers a retry", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("1 of 3 stages")).toBeInTheDocument());

    getSync.mockRejectedValue(new ApiError(503, "HTTP_503", "Service unavailable"));
    await advance(2100);
    const callsAtFirstFailure = getSync.mock.calls.length;
    await advance(1100);
    expect(getSync.mock.calls.length).toBe(callsAtFirstFailure + 1);
    await advance(2100);
    expect(getSync.mock.calls.length).toBe(callsAtFirstFailure + 2);
    await advance(4100);
    expect(getSync.mock.calls.length).toBe(callsAtFirstFailure + 3);

    const settled = getSync.mock.calls.length;
    await advance(60_000);
    expect(getSync.mock.calls.length).toBe(settled);
    expect(await screen.findByRole("alert")).toHaveTextContent("The weather status could not be loaded.");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("does not retry or keep polling after an authorization error", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("1 of 3 stages")).toBeInTheDocument());

    getSync.mockRejectedValue(new ApiError(401, "HTTP_401", "Session expired"));
    await advance(2100);
    const callsAtFailure = getSync.mock.calls.length;
    await advance(60_000);
    expect(getSync.mock.calls.length).toBe(callsAtFailure);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("retries a rate-limited status request and keeps polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderSection();
    await waitFor(() => expect(screen.getByText("1 of 3 stages")).toBeInTheDocument());

    getSync.mockRejectedValueOnce(new ApiError(429, "HTTP_429", "Too many requests"));
    getSync.mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 2 })));
    await advance(2100);
    await advance(3000);
    await waitFor(() => expect(screen.getByText("2 of 3 stages")).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("recovers from a failed first status request with the retry button", async () => {
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockRejectedValue(new ApiError(403, "HTTP_403", "Forbidden"));
    renderSection();
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByRole("button", { name: "Fetch weather" })).toBeDisabled();

    getSync.mockResolvedValue(syncState(null));
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getByRole("button", { name: "Fetch weather" })).toBeEnabled());
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("explains an exhausted quota or rate limit", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "quota_exhausted", stages_done: 1 })),
    );
    renderSection();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The weather quota or rate limit was reached. Try again later; weather already fetched is kept.",
    );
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

  const NEEDS_SYNC_WEATHER: ActivityWeatherOut = {
    project_id: "proj-1",
    stages: [
      { ...LOADED_WEATHER.stages[0]!, state: "needs_sync" },
      { stage_id: "s-2", state: "needs_sync", skip_reason: null, samples: [] },
    ],
  };

  it("shows the needs-sync hint only when a weather metric is selected", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.mocked(weatherApi.get).mockResolvedValue(NEEDS_SYNC_WEATHER);
    const plain = renderSection(["speed"]);
    await screen.findByRole("button", { name: "Fetch weather" });
    await waitFor(() => expect(weatherApi.get).toHaveBeenCalled());
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByText(/no weather yet or changed/i)).toBeNull();
    plain.unmount();

    renderSection(["weather-wind"]);
    expect(await screen.findByText(/2 stages have no weather yet or changed/i)).toBeInTheDocument();
    expect(screen.queryByTestId("weather-missing-hint")).toBeNull();
  });

  it("does not show the needs-sync hint together with the missing-weather hint", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.mocked(weatherApi.get).mockResolvedValue({
      project_id: "proj-1",
      stages: [{ stage_id: "s-1", state: "needs_sync", skip_reason: null, samples: [] }],
    });
    renderSection(["weather-wind"]);
    expect(await screen.findByTestId("weather-missing-hint")).toBeInTheDocument();
    expect(screen.queryByText(/no weather yet or changed/i)).toBeNull();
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
