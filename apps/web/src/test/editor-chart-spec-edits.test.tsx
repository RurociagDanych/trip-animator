import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { clearCsrfToken } from "../lib/api/client";
import { useEditorStore } from "../lib/state/editor-store";
import { createAppRouter } from "../router";
import { geometry, jsonResponse, project } from "./editor-route-fixtures";

const uplotMock = vi.hoisted(() => ({ created: 0 }));
vi.mock("uplot", () => ({
  default: class {
    constructor() {
      uplotMock.created += 1;
    }
    destroy() {}
    setCursor() {}
  },
}));
vi.mock("../components/stage/TripStageCanvas", () => ({ TripStageCanvas: () => null }));
vi.mock("../components/charts/StoryTrackStrip", () => ({ StoryTrackStrip: () => null }));

const CHART_POINTS = [
  { cum_dist_m: 0, elev_m: 100, speed_mps: 5, grade_pct: 1, hr_bpm: null, watts: null },
  { cum_dist_m: 10000, elev_m: 200, speed_mps: 5, grade_pct: 1, hr_bpm: null, watts: null },
];

function installFetch() {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    if (url.includes("/api/v1/auth/me")) {
      return jsonResponse({
        user: { id: "u-1", email: "dev@x", display_name: "Dev", strava_connected: false },
        csrf_token: "csrf-memo",
        dev_auth_enabled: true,
      });
    }
    if (url.includes("/api/v1/public-config")) {
      return jsonResponse({ dev_auth_enabled: true, strava_configured: false, google_photos_configured: false });
    }
    const match = /\/api\/v1\/projects\/proj-a(\/[^?]*)?/.exec(url);
    if (!match) return jsonResponse({});
    const rest = match[1] ?? "";
    if (rest === "") return jsonResponse(project("proj-a", "Alpha Stage"));
    if (rest.includes("/geometry")) return jsonResponse(geometry("proj-a", "Alpha Stage"));
    if (rest.includes("/telemetry/chart")) {
      return jsonResponse({ project_id: "proj-a", total_distance_m: 10_000, points: CHART_POINTS });
    }
    if (rest.includes("/telemetry/highlights")) {
      return jsonResponse({ project_id: "proj-a", climbs: [], splits: [], dwell_stops: [], peak_efforts: [], geo_context: [] });
    }
    if (rest.includes("/photos") || rest.includes("/renders")) return jsonResponse([]);
    return jsonResponse({});
  });
}

describe("TelemetryChart in the real editor", () => {
  beforeEach(() => {
    clearCsrfToken();
    useEditorStore.getState().resetEditor();
    uplotMock.created = 0;
    vi.spyOn(window.navigator, "userAgent", "get").mockReturnValue("test-browser");
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({} as unknown as RenderingContext);
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("rebuilds uPlot for smoothing changes but not for unrelated spec edits", async () => {
    installFetch();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const router = createAppRouter(createMemoryHistory({ initialEntries: ["/projects/proj-a"] }));
    render(<App router={router} queryClient={queryClient} />);
    await screen.findByText("Alpha Stage");
    await waitFor(() => expect(uplotMock.created).toBeGreaterThan(0));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 100));
    });

    const settled = uplotMock.created;
    for (const value of [true, false, true]) {
      act(() => useEditorStore.getState().updateSpec({ show_photos: value }));
    }
    expect(uplotMock.created - settled).toBe(0);

    act(() => useEditorStore.getState().updateSpec({ telemetry_smoothing: 9 }));
    await waitFor(() => expect(uplotMock.created - settled).toBe(1));
  });
});
