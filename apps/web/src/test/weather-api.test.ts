import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearCsrfToken, setCsrfToken } from "../lib/api/client";
import { weatherApi } from "../lib/api/endpoints";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("weatherApi", () => {
  beforeEach(() => {
    clearCsrfToken();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("starts a Weather Sync with POST and the CSRF header", async () => {
    setCsrfToken("csrf-weather");
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ id: "sync-1", status: "queued" }, 202));

    const sync = await weatherApi.startSync("proj-1");

    expect(sync).toMatchObject({ id: "sync-1", status: "queued" });
    expect(String(fetchSpy.mock.calls[0]?.[0])).toBe("/api/v1/projects/proj-1/weather-sync");
    expect(fetchSpy.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(new Headers(fetchSpy.mock.calls[0]?.[1]?.headers).get("X-CSRF-Token")).toBe("csrf-weather");
  });

  it("reads the latest sync and the Activity Weather with GET and no CSRF header", async () => {
    setCsrfToken("csrf-weather");
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse({ weather_available: true, sync: null }))
      .mockResolvedValueOnce(jsonResponse({ project_id: "proj-1", stages: [] }));

    const state = await weatherApi.getSync("proj-1");
    const weather = await weatherApi.get("proj-1");

    expect(state).toEqual({ weather_available: true, sync: null });
    expect(weather).toEqual({ project_id: "proj-1", stages: [] });
    expect(String(fetchSpy.mock.calls[0]?.[0])).toBe("/api/v1/projects/proj-1/weather-sync");
    expect(String(fetchSpy.mock.calls[1]?.[0])).toBe("/api/v1/projects/proj-1/weather");
    for (const call of fetchSpy.mock.calls) {
      expect(call[1]?.method).toBe("GET");
      expect(new Headers(call[1]?.headers).get("X-CSRF-Token")).toBeNull();
    }
  });

  it("surfaces the 409 of an unconfigured provider as an ApiError", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ detail: "Weather provider is not configured" }, 409),
    );
    await expect(weatherApi.startSync("proj-1")).rejects.toMatchObject({
      status: 409,
      message: "Weather provider is not configured",
    });
  });
});
