import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExportPanel } from "../components/editor/ExportPanel";
import { createDefaultRenderSpecV2 } from "../lib/api/types";

const STILL_FETCHING = "Weather is still being fetched; try again when the Weather Sync finishes";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("ExportPanel while a Weather Sync is active", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows the API message when the server render is rejected with 409", async () => {
    const posted: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      const method = init?.method ?? "GET";
      if (url.includes("/api/v1/projects/proj-1/renders/quote")) {
        return jsonResponse({
          credits: 100, width: 1920, height: 1080, fps: 30, film_seconds: 60,
          cinematic_photo_stop_seconds: 0, terrain_3d: false, terrain_multiplier: 1,
          cached: false, balance: 500, sufficient: true,
        });
      }
      if (url.includes("/api/v1/projects/proj-1/renders") && method === "POST") {
        posted.push(url);
        return jsonResponse({ detail: STILL_FETCHING }, 409);
      }
      if (url.includes("/api/v1/projects/proj-1/renders")) return jsonResponse([]);
      if (url.includes("/api/v1/credits")) return jsonResponse({ balance: 500, entries: [] });
      return jsonResponse({});
    });
    const spec = createDefaultRenderSpecV2();
    spec.statistics_panels[0]!.metrics = ["speed", "weather-temperature"] as never;

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ExportPanel projectId="proj-1" spec={spec} stageCount={1} onFlushSave={async () => true} />
      </QueryClientProvider>,
    );
    const serverButton = await screen.findByRole("button", { name: /Server/i });
    await vi.waitFor(() => expect(serverButton).toBeEnabled());
    fireEvent.click(serverButton);

    expect(await screen.findByText(STILL_FETCHING)).toBeInTheDocument();
    expect(posted).toHaveLength(1);
  });
});
