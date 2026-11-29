import { screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../lib/api/client";
import { weatherApi } from "../lib/api/endpoints";
import {
  advance,
  EMPTY_WEATHER,
  makeSync,
  READY_WEATHER,
  renderHud,
  syncState,
} from "./weather-sync-host";

const METRICS = ["weather-temperature"] as const;

describe("Weather Sync polling and reload", () => {
  beforeEach(() => {
    vi.spyOn(weatherApi, "get").mockResolvedValue(EMPTY_WEATHER);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("polls every 2 seconds with progress and reloads the weather when the sync succeeds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderHud({ metrics: [...METRICS] });

    expect(await screen.findByText("Fetching weather... 1 of 3 stages")).toBeInTheDocument();
    const callsAfterStart = getSync.mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(callsAfterStart);

    vi.mocked(weatherApi.get).mockResolvedValue(READY_WEATHER);
    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    await advance(2100);
    expect(await screen.findByText("Weather fetched")).toBeInTheDocument();
    expect(screen.queryByText(/Fetching weather/)).toBeNull();

    const settledCalls = getSync.mock.calls.length;
    await advance(6000);
    expect(getSync.mock.calls.length).toBe(settledCalls);
  });

  it("announces progress through a polite live region", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "running", stages_done: 2 })),
    );
    renderHud({ metrics: [...METRICS] });
    const region = await screen.findByTestId("weather-status");
    expect(region).toHaveAttribute("aria-live", "polite");
    await waitFor(() => expect(region).toHaveTextContent("2 of 3 stages"));
  });

  it("keeps polling and reloads the weather after the HUD tab is closed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    const view = renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");

    view.update({ section: "camera" });
    expect(screen.queryByTestId("weather-status")).toBeNull();
    const callsAtClose = getSync.mock.calls.length;
    const weatherCallsAtClose = vi.mocked(weatherApi.get).mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(callsAtClose);

    getSync.mockResolvedValue(syncState(makeSync({ status: "succeeded", stages_done: 3 })));
    await advance(2100);
    await waitFor(() =>
      expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThan(weatherCallsAtClose),
    );
  });

  it("reloads the weather after a failed sync too", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");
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
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");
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
    renderHud({ metrics: [...METRICS] });
    await waitFor(() => expect(vi.mocked(weatherApi.get).mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("does not reload weather that is newer than the last finished sync", async () => {
    vi.spyOn(weatherApi, "getSync").mockResolvedValue(
      syncState(makeSync({ status: "succeeded", stages_done: 3, finished_at: "2001-01-01T00:00:00Z" })),
    );
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Weather fetched");
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(vi.mocked(weatherApi.get)).toHaveBeenCalledTimes(1);
  });

  it("resumes polling for a sync that is already running when the editor opens", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 2 })));
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 2 of 3 stages");
    const calls = getSync.mock.calls.length;
    await advance(2100);
    expect(getSync.mock.calls.length).toBeGreaterThan(calls);
  });

  it("stops polling after repeated status failures with growing delays and offers a retry", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const getSync = vi
      .spyOn(weatherApi, "getSync")
      .mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 1 })));
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");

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
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");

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
    renderHud({ metrics: [...METRICS] });
    await screen.findByText("Fetching weather... 1 of 3 stages");

    getSync.mockRejectedValueOnce(new ApiError(429, "HTTP_429", "Too many requests"));
    getSync.mockResolvedValue(syncState(makeSync({ status: "running", stages_done: 2 })));
    await advance(2100);
    await advance(3000);
    await screen.findByText("Fetching weather... 2 of 3 stages");
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
