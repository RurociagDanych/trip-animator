import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { act, render, screen, waitFor } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { EditorPlaybackDockProps } from "../components/editor/EditorPlaybackDock";
import { clearCsrfToken } from "../lib/api/client";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import { useEditorStore } from "../lib/state/editor-store";
import { createAppRouter } from "../router";

const dockSpy = vi.hoisted(() => ({
  renders: 0,
  last: null as null | { timelineStages: unknown; onTrimBrush: unknown },
}));

vi.mock("../components/editor/EditorPlaybackDock", async () => {
  const actual = await vi.importActual<{
    EditorPlaybackDock: ComponentType<EditorPlaybackDockProps>;
  }>("../components/editor/EditorPlaybackDock");
  return {
    ...actual,
    EditorPlaybackDock: (props: EditorPlaybackDockProps) => {
      dockSpy.renders += 1;
      dockSpy.last = { timelineStages: props.timelineStages, onTrimBrush: props.onTrimBrush };
      return null;
    },
  };
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function project(id: string, stageName: string) {
  const stageId = `${id}-s1`;
  return {
    id,
    title: `Title ${id}`,
    revision: 1,
    stage_count: 1,
    total_distance_m: 10_000,
    settings: createDefaultRenderSpecV2(),
    share_enabled: false,
    share_slug: null,
    share_created_at: null,
    created_at: "2001-06-14T08:00:00Z",
    updated_at: "2001-06-14T08:00:00Z",
    stages: [
      {
        id: stageId,
        project_id: id,
        source_type: "gpx",
        activity_type: "cycling",
        external_source_id: null,
        strava_activity_id: null,
        name: stageName,
        stage_order: 0,
        day_index: 1,
        trim_start_s: null,
        trim_end_s: null,
        started_at: "2001-06-14T08:00:00Z",
        point_count: 2,
        distance_m: 10_000,
        elevation_gain_m: 300,
        elevation_loss_m: 100,
        moving_seconds: 1800,
        elapsed_seconds: 1800,
        has_timestamps: true,
        min_lat: 0.1,
        max_lat: 0.2,
        min_lon: 0.1,
        max_lon: 0.2,
        warnings: [],
        created_at: "2001-06-14T08:00:00Z",
      },
    ],
  };
}

function geometry(id: string, stageName: string) {
  return {
    type: "Feature",
    id: `${id}-s1`,
    geometry: {
      type: "MultiLineString",
      coordinates: [
        [
          [0.1, 0.1],
          [0.2, 0.2],
        ],
      ],
    },
    properties: {
      lod: "medium",
      point_count: 2,
      original_point_count: 2,
      segment_count: 1,
      bbox: [0.1, 0.1, 0.2, 0.2],
      crosses_antimeridian: false,
      stage_id: `${id}-s1`,
      name: stageName,
      day_index: 1,
      stage_order: 0,
      source_type: "gpx",
      distance_m: 10_000,
      elevation_gain_m: 300,
    },
  };
}

interface Harness {
  releaseBeta: () => void;
  patchedUrls: string[];
}

function installFetch(): Harness {
  let releaseBeta: () => void = () => undefined;
  const betaGate = new Promise<void>((resolve) => {
    releaseBeta = resolve;
  });
  const patchedUrls: string[] = [];
  const names: Record<string, string> = { "proj-a": "Alpha Stage", "proj-b": "Beta Stage" };

  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    const method = init?.method ?? (input instanceof Request ? input.method : "GET");
    if (url.includes("/api/v1/auth/me")) {
      return jsonResponse({
        user: { id: "u-1", email: "dev@trip-animator.local", display_name: "Dev", strava_connected: false },
        csrf_token: "csrf-memo",
        dev_auth_enabled: true,
      });
    }
    if (url.includes("/api/v1/public-config")) {
      return jsonResponse({
        dev_auth_enabled: true,
        strava_configured: false,
        google_photos_configured: false,
      });
    }
    const match = /\/api\/v1\/projects\/(proj-[ab])(\/[^?]*)?/.exec(url);
    if (match) {
      const id = match[1]!;
      const rest = match[2] ?? "";
      if (id === "proj-b") {
        await betaGate;
      }
      if (rest === "" && method === "PATCH") {
        patchedUrls.push(url);
        return jsonResponse({ ...project(id, names[id]!), revision: 2 });
      }
      if (rest === "") {
        return jsonResponse(project(id, names[id]!));
      }
      if (rest.includes("/geometry")) {
        return jsonResponse(geometry(id, names[id]!));
      }
      if (rest.includes("/telemetry/chart")) {
        return jsonResponse({ project_id: id, total_distance_m: 10_000, points: [] });
      }
      if (rest.includes("/telemetry/highlights")) {
        return jsonResponse({
          project_id: id,
          climbs: [],
          splits: [],
          dwell_stops: [],
          peak_efforts: [],
          geo_context: [],
        });
      }
      if (rest.includes("/photos") || rest.includes("/renders")) {
        return jsonResponse([]);
      }
    }
    return jsonResponse({});
  });
  return { releaseBeta, patchedUrls };
}

function renderEditor() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const history = createMemoryHistory({ initialEntries: ["/projects/proj-a"] });
  const router = createAppRouter(history);
  render(<App router={router} queryClient={queryClient} />);
  return { router };
}

describe("EditorPage memoization and project switch", () => {
  beforeEach(() => {
    clearCsrfToken();
    dockSpy.renders = 0;
    dockSpy.last = null;
    useEditorStore.getState().resetEditor();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps timelineStages and onTrimBrush identity across an unrelated re-render", async () => {
    installFetch();
    renderEditor();
    await screen.findByText("Alpha Stage");
    await waitFor(() => {
      expect((dockSpy.last?.timelineStages as unknown[] | undefined)?.length).toBe(1);
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });

    const before = dockSpy.last!;
    const rendersBefore = dockSpy.renders;
    act(() => {
      useEditorStore.getState().setSidebarTab("photos");
    });
    act(() => {
      useEditorStore.getState().setSidebarTab("stages");
    });

    expect(dockSpy.renders).toBeGreaterThan(rendersBefore);
    expect(dockSpy.last!.timelineStages).toBe(before.timelineStages);
    expect(dockSpy.last!.onTrimBrush).toBe(before.onTrimBrush);
  });

  it("shows no previous project state while the next project loads", async () => {
    const harness = installFetch();
    const { router } = renderEditor();
    await screen.findByText("Alpha Stage");
    act(() => {
      useEditorStore.getState().setCurrentTimeRatio(0.5);
      useEditorStore.getState().setPlaying(true);
    });

    await act(async () => {
      await router.navigate({ to: "/projects/$projectId", params: { projectId: "proj-b" } });
    });

    expect(screen.queryByText("Alpha Stage")).not.toBeInTheDocument();
    const state = useEditorStore.getState();
    expect(state.stages).toHaveLength(0);
    expect(state.currentTimeRatio).toBe(0);
    expect(state.isPlaying).toBe(false);

    await act(async () => {
      harness.releaseBeta();
    });
    expect(await screen.findByText("Beta Stage")).toBeInTheDocument();
    expect(useEditorStore.getState().projectId).toBe("proj-b");
    expect(screen.queryByText("Alpha Stage")).not.toBeInTheDocument();
  });

  it("saves unsaved changes of the previous project before resetting", async () => {
    const harness = installFetch();
    const { router } = renderEditor();
    await screen.findByText("Alpha Stage");
    act(() => {
      useEditorStore.getState().setTitle("Edited title");
    });
    expect(useEditorStore.getState().hasUnsavedChanges).toBe(true);

    await act(async () => {
      await router.navigate({ to: "/projects/$projectId", params: { projectId: "proj-b" } });
    });
    await act(async () => {
      harness.releaseBeta();
    });
    await screen.findByText("Beta Stage");

    expect(harness.patchedUrls).toHaveLength(1);
    expect(harness.patchedUrls[0]).toContain("/projects/proj-a");
    expect(useEditorStore.getState().title).toBe("Title proj-b");
  });
});
