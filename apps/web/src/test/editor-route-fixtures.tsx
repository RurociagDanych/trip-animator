import { QueryClient } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { App } from "../App";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import { createAppRouter } from "../router";

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function project(id: string, stageName: string, revision = 1) {
  const stageId = `${id}-s1`;
  return {
    id,
    title: `Title ${id}`,
    revision,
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
        source_type: "gpx" as const,
        activity_type: "cycling" as const,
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

export function geometry(id: string, stageName: string) {
  return {
    type: "Feature",
    id: `${id}-s1`,
    geometry: { type: "MultiLineString", coordinates: [[[0.1, 0.1], [0.2, 0.2]]] },
    properties: {
      lod: "medium", point_count: 2, original_point_count: 2, segment_count: 1,
      bbox: [0.1, 0.1, 0.2, 0.2], crosses_antimeridian: false, stage_id: `${id}-s1`,
      name: stageName, day_index: 1, stage_order: 0, source_type: "gpx" as const,
      distance_m: 10_000, elevation_gain_m: 300,
    },
  };
}

export interface Patch {
  id: string;
  body: { revision?: number; title?: string };
  status: number;
}

export interface Harness {
  releaseAlphaPatch: (status?: number) => void;
  patches: Patch[];
  requests: string[];
}

const NAMES: Record<string, string> = { "proj-a": "Alpha Stage", "proj-b": "Beta Stage" };

export function installFetch(opts: { gateAlphaPatch?: boolean; failGeometry?: boolean } = {}): Harness {
  let release: (status: number) => void = () => undefined;
  const gate = new Promise<number>((resolve) => {
    release = resolve;
  });
  const patches: Patch[] = [];
  const requests: string[] = [];
  const server: Record<string, { revision: number; title: string }> = {
    "proj-a": { revision: 1, title: "Title proj-a" },
    "proj-b": { revision: 1, title: "Title proj-b" },
  };
  let alphaGated = Boolean(opts.gateAlphaPatch);
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    const method = init?.method ?? (input instanceof Request ? input.method : "GET");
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
    const match = /\/api\/v1\/projects\/(proj-[ab])(\/[^?]*)?/i.exec(url);
    if (!match) return jsonResponse({});
    const id = match[1]!.toLowerCase();
    const rest = match[2] ?? "";
    requests.push(`${method} ${id}${rest}`);
    const current = server[id]!;
    if (rest === "" && method === "PATCH") {
      const body = JSON.parse(String(init?.body ?? "{}")) as Patch["body"];
      let status = 200;
      if (id === "proj-a" && alphaGated) {
        patches.push({ id, body, status: 0 });
        const entry = patches[patches.length - 1]!;
        alphaGated = false;
        status = await gate;
        entry.status = status;
      } else if (body.revision !== current.revision) {
        status = 409;
        patches.push({ id, body, status });
      } else {
        patches.push({ id, body, status });
      }
      if (status !== 200) return jsonResponse({ detail: "rejected" }, status);
      current.revision += 1;
      current.title = body.title ?? current.title;
      return jsonResponse({ ...project(id, NAMES[id]!, current.revision), title: current.title });
    }
    if (rest === "") return jsonResponse({ ...project(id, NAMES[id]!, current.revision), title: current.title });
    if (rest.includes("/geometry")) {
      if (opts.failGeometry) return jsonResponse({ detail: "boom" }, 500);
      return jsonResponse(geometry(id, NAMES[id]!));
    }
    if (rest.includes("/telemetry/chart")) return jsonResponse({ project_id: id, total_distance_m: 10_000, points: [] });
    if (rest.includes("/telemetry/highlights")) {
      return jsonResponse({ project_id: id, climbs: [], splits: [], dwell_stops: [], peak_efforts: [], geo_context: [] });
    }
    if (rest.includes("/photos") || rest.includes("/renders")) return jsonResponse([]);
    return jsonResponse({});
  });
  return { releaseAlphaPatch: (status = 200) => release(status), patches, requests };
}

export function renderEditor(path = "/projects/proj-a") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }));
  const { unmount } = render(<App router={router} queryClient={queryClient} />);
  return { router, queryClient, unmount };
}
