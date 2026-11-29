import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../lib/api/client";
import { weatherApi } from "../lib/api/endpoints";
import { weatherSyncQueryKey } from "../lib/query/weather-queries";
import {
  advance,
  makeSync,
  NEEDS_SYNC_WEATHER,
  READY_WEATHER,
  renderHud,
  syncState,
  weatherOf,
} from "./weather-sync-host";

const TEMPERATURE = "Temperature (weather)";

async function settle() {
  await waitFor(() => expect(weatherApi.get).toHaveBeenCalled());
  await waitFor(() => expect(weatherApi.getSync).toHaveBeenCalled());
  await new Promise((resolve) => setTimeout(resolve, 30));
}

function tick(label: string) {
  fireEvent.click(screen.getByRole("checkbox", { name: label }));
}

describe("automatic Weather Sync", () => {
  beforeEach(() => {
    vi.spyOn(weatherApi, "get").mockResolvedValue(NEEDS_SYNC_WEATHER);
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.spyOn(weatherApi, "startSync").mockResolvedValue(makeSync());
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("starts exactly one sync when a weather metric is ticked, also under strict mode", async () => {
    renderHud({ strict: true });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();

    tick(TEMPERATURE);

    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledWith("proj-1"));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(weatherApi.startSync).toHaveBeenCalledTimes(1);
  });

  it("starts a sync on load when a weather metric is already selected and stages need weather", async () => {
    renderHud({ metrics: ["weather-wind"], strict: true });
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));
  });

  it("does not start a sync without a weather metric", async () => {
    renderHud({ metrics: ["speed"] });
    await settle();
    tick("Elevation");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(weatherApi.startSync).not.toHaveBeenCalled();
  });

  it("does not start a sync when weather is not available on the server", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(syncState(null, false));
    renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();
  });

  it("does not start a sync when every stage already has weather", async () => {
    vi.mocked(weatherApi.get).mockResolvedValue(READY_WEATHER);
    renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();
  });

  it("does not start a sync for stages that are only skipped", async () => {
    vi.mocked(weatherApi.get).mockResolvedValue(weatherOf("skipped"));
    renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();
  });

  it("does not start a sync while one is queued or running", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 1 })),
    );
    renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();
  });

  it("starts a new sync when a stage change leaves stages without weather", async () => {
    vi.mocked(weatherApi.get).mockResolvedValue(READY_WEATHER);
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    const view = renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();

    vi.mocked(weatherApi.get).mockResolvedValue(NEEDS_SYNC_WEATHER);
    view.update({ stagesKey: "v2" });
    await view.invalidateWeather();

    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));
  });

  it("does not restart after a failed sync until Retry is clicked", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderHud({ strict: true });
    await settle();
    tick(TEMPERATURE);
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));

    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "quota_exhausted", stages_done: 1 })),
    );
    await advance(2100);
    expect(await screen.findByText("Weather limit reached, try again later")).toBeInTheDocument();
    await advance(10_000);
    expect(weatherApi.startSync).toHaveBeenCalledTimes(1);

    vi.mocked(weatherApi.startSync).mockResolvedValue(makeSync({ id: "sync-2" }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(2));
  });

  it("starts again after a failed sync once the stages change", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "provider_error" })),
    );
    const view = renderHud({ metrics: ["weather-wind"] });
    await settle();
    expect(weatherApi.startSync).not.toHaveBeenCalled();

    view.update({ stagesKey: "v2" });
    await view.invalidateWeather();
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));
  });

  it("does not start a second sync when a sync running at open finishes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 1 })),
    );
    renderHud({ metrics: ["weather-wind"], strict: true });
    expect(await screen.findByText("Fetching weather... 1 of 3 stages")).toBeInTheDocument();

    vi.mocked(weatherApi.get).mockResolvedValue(READY_WEATHER);
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    await advance(2100);
    await advance(3000);
    expect(weatherApi.startSync).not.toHaveBeenCalled();
    expect(await screen.findByText("Weather fetched")).toBeInTheDocument();
  });

  it("does not start a sync again when a request to start it was rejected", async () => {
    vi.mocked(weatherApi.startSync).mockRejectedValue(
      new ApiError(500, "HTTP_500", "Internal error"),
    );
    renderHud({ metrics: ["weather-wind"], strict: true });
    expect(await screen.findByText("Weather could not be fetched")).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(weatherApi.startSync).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows the server message when the start request is rate limited and does not start again", async () => {
    vi.mocked(weatherApi.startSync).mockRejectedValue(
      new ApiError(429, "HTTP_429", "Too many weather syncs, slow down"),
    );
    renderHud({ metrics: ["weather-wind"], strict: true });
    expect(await screen.findByText("Too many weather syncs, slow down")).toBeInTheDocument();
    expect(screen.queryByText("Weather could not be fetched")).toBeNull();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(weatherApi.startSync).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("falls back to a fixed text when the rate limit response has no message", async () => {
    vi.mocked(weatherApi.startSync).mockRejectedValue(new ApiError(429, "HTTP_429", ""));
    renderHud({ metrics: ["weather-wind"] });
    expect(
      await screen.findByText("Weather requests are limited, try again later"),
    ).toBeInTheDocument();
  });

  it("clears a failed start message once a later sync succeeds", async () => {
    vi.mocked(weatherApi.startSync).mockRejectedValue(new ApiError(500, "HTTP_500", "Internal error"));
    const view = renderHud({ metrics: ["weather-wind"] });
    expect(await screen.findByText("Weather could not be fetched")).toBeInTheDocument();

    vi.mocked(weatherApi.get).mockResolvedValue(READY_WEATHER);
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ id: "sync-9", status: "succeeded", stages_done: 3 })),
    );
    await act(async () => {
      await view.client.invalidateQueries({ queryKey: weatherSyncQueryKey("proj-1") });
    });
    expect(await screen.findByText("Weather fetched")).toBeInTheDocument();
    expect(screen.queryByText("Weather could not be fetched")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("says how many stages still need weather after a sync and retries on request", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(weatherApi.startSync).mockResolvedValue(makeSync({ status: "running" }));
    vi.mocked(weatherApi.getSync).mockResolvedValue(syncState(null));
    renderHud({ metrics: ["weather-wind"], strict: true });
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));

    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    await advance(2100);
    await advance(3000);
    expect(await screen.findByText("3 stages still need weather")).toBeInTheDocument();
    expect(screen.queryByText("Weather fetched")).toBeNull();
    expect(weatherApi.startSync).toHaveBeenCalledTimes(1);

    vi.mocked(weatherApi.startSync).mockResolvedValue(makeSync({ id: "sync-2" }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(2));
  });

  it("does not offer Retry for missing stages while the weather reloads after a sync", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(weatherApi.startSync).mockResolvedValue(makeSync({ status: "running" }));
    vi.mocked(weatherApi.getSync).mockResolvedValue(syncState(null));
    renderHud({ metrics: ["weather-wind"] });
    await waitFor(() => expect(weatherApi.startSync).toHaveBeenCalledTimes(1));

    vi.mocked(weatherApi.get).mockReturnValue(new Promise(() => undefined));
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    await advance(2100);
    await advance(3000);

    await waitFor(() => expect(weatherApi.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("3 stages still need weather")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});

describe("weather status line", () => {
  beforeEach(() => {
    vi.spyOn(weatherApi, "get").mockResolvedValue(READY_WEATHER);
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(syncState(null));
    vi.spyOn(weatherApi, "startSync").mockResolvedValue(makeSync());
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("shows nothing about weather when no weather metric is selected", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    renderHud({ metrics: ["speed"] });
    await settle();
    expect(screen.queryByTestId("weather-status")).toBeNull();
    expect(screen.queryByTestId("weather-credit")).toBeNull();
    expect(screen.queryByText(/weather fetched/i)).toBeNull();
  });

  it("places the status line above the metric checkboxes of the panel", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    renderHud({ metrics: ["weather-temperature"] });
    const status = await screen.findByTestId("weather-status");
    const panel = screen.getByRole("group", { name: "Statistics panel 1" });
    expect(panel).toContainElement(status);
    for (const label of ["Speed", TEMPERATURE]) {
      const checkbox = within(panel).getByRole("checkbox", { name: label });
      expect(status.compareDocumentPosition(checkbox) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.queryByRole("group", { name: "Weather" })).toBeNull();
  });

  it("shows 'Fetched' text and the credit when the sync succeeded", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3 })),
    );
    renderHud({ metrics: ["weather-temperature"] });
    expect(await screen.findByText("Weather fetched")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Visual Crossing" });
    expect(link).toHaveAttribute("href", "https://www.visualcrossing.com/");
    expect(link.parentElement).toHaveTextContent("Weather Data Provided by Visual Crossing");
  });

  it("shows the fetching text with stages done of total", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 1 })),
    );
    renderHud({ metrics: ["weather-temperature"] });
    expect(await screen.findByText("Fetching weather... 1 of 3 stages")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /fetch weather/i })).toBeNull();
  });

  it("shows the limit text with Retry after a quota error", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "quota_exhausted" })),
    );
    renderHud({ metrics: ["weather-temperature"] });
    expect(await screen.findByText("Weather limit reached, try again later")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows the generic error text with Retry after a provider error", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "provider_error" })),
    );
    renderHud({ metrics: ["weather-temperature"] });
    expect(await screen.findByText("Weather could not be fetched")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("warns about skipped stages by name with their reason", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 1, skipped_stage_ids: ["s-2", "s-3"] })),
    );
    vi.mocked(weatherApi.get).mockResolvedValue({
      project_id: "proj-1",
      stages: [
        ...READY_WEATHER.stages.slice(0, 1),
        { stage_id: "s-2", state: "skipped", skip_reason: "no_data", samples: [] },
        { stage_id: "s-3", state: "skipped", skip_reason: "too_long", samples: [] },
      ],
    });
    renderHud({ metrics: ["weather-temperature"] });
    const warning = await screen.findByTestId("weather-skipped-warning");
    expect(warning).toHaveTextContent("Second Fictional Stage");
    expect(warning).toHaveTextContent(/no timestamps or GPS/i);
    expect(warning).toHaveTextContent("Third Fictional Stage");
    expect(warning).toHaveTextContent(/longer than 14 days/i);
    expect(warning).not.toHaveTextContent("Fictional Meridian Stage");
  });

  it("disables the weather metric checkboxes with an explanation when weather is unavailable", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(syncState(null, false));
    renderHud({ metrics: ["speed"] });
    await waitFor(() => expect(screen.getByRole("checkbox", { name: TEMPERATURE })).toBeDisabled());
    for (const label of ["Conditions (weather)", "Wind (weather)", "Precipitation (weather)"]) {
      expect(screen.getByRole("checkbox", { name: label })).toBeDisabled();
    }
    expect(screen.getByRole("checkbox", { name: "Speed" })).toBeEnabled();
    expect(screen.getByText(/weather is not configured on this server/i)).toBeInTheDocument();
  });

  it("keeps weather checkboxes enabled while availability is not known yet", async () => {
    vi.spyOn(weatherApi, "getSync").mockReturnValue(new Promise(() => undefined));
    renderHud({ metrics: ["speed"] });
    expect(screen.getByRole("checkbox", { name: TEMPERATURE })).toBeEnabled();
  });

  it("offers a Retry for a status request that failed for good", async () => {
    const getSync = vi
      .mocked(weatherApi.getSync)
      .mockRejectedValue(new ApiError(403, "HTTP_403", "Forbidden"));
    renderHud({ metrics: ["weather-temperature"] });
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByRole("alert")).toHaveTextContent("The weather status could not be loaded.");

    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    fireEvent.click(retry);
    expect(await screen.findByText("Weather fetched")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("lists skipped stages without Retry or a count of stages that need weather", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 1, skipped_stage_ids: ["s-2"] })),
    );
    vi.mocked(weatherApi.get).mockResolvedValue({
      project_id: "proj-1",
      stages: [
        ...READY_WEATHER.stages.slice(0, 1),
        { stage_id: "s-2", state: "skipped", skip_reason: "unreadable", samples: [] },
      ],
    });
    renderHud({ metrics: ["weather-temperature"] });
    expect(await screen.findByTestId("weather-skipped-warning")).toHaveTextContent("Second Fictional Stage");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(screen.queryByText(/still need/)).toBeNull();
  });

  it("shows one status line above the first panel that uses a weather metric", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "failed", error_code: "provider_error" })),
    );
    renderHud({ metrics: ["speed"], secondMetrics: ["weather-wind"] });
    await screen.findByRole("button", { name: "Retry" });
    const second = screen.getByRole("group", { name: "Statistics panel 2" });
    expect(second).toContainElement(screen.getByTestId("weather-status"));
    expect(screen.getAllByTestId("weather-status")).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
  });

  it("shows one status line when both panels use weather metrics", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 1 })),
    );
    renderHud({ metrics: ["weather-temperature"], secondMetrics: ["weather-wind"] });
    const status = await screen.findByTestId("weather-status");
    expect(screen.getByRole("group", { name: "Statistics panel 1" })).toContainElement(status);
    expect(screen.getAllByTestId("weather-status")).toHaveLength(1);
    expect(screen.getAllByTestId("weather-credit")).toHaveLength(1);
  });

  it("shows the unavailable notice once, in the first panel", async () => {
    vi.mocked(weatherApi.getSync).mockResolvedValue(syncState(null, false));
    renderHud({ metrics: ["speed"], secondMetrics: ["speed"] });
    const notice = await screen.findByText(/weather is not configured on this server/i);
    expect(screen.getByRole("group", { name: "Statistics panel 1" })).toContainElement(notice);
    expect(screen.getAllByText(/weather is not configured on this server/i)).toHaveLength(1);
  });
});
