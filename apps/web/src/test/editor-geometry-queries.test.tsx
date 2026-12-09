import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearCsrfToken } from "../lib/api/client";
import { useEditorStore } from "../lib/state/editor-store";
import { installFetch, renderEditor } from "./editor-route-fixtures";

const canvasSpy = vi.hoisted(() => ({
  geometryStatus: null as null | { onRetryFailed?: () => void; errorCount: number },
}));

vi.mock("../components/editor/EditorPlaybackDock", () => ({
  EditorPlaybackDock: (props: { geometryStatus: typeof canvasSpy.geometryStatus }) => {
    canvasSpy.geometryStatus = props.geometryStatus;
    return null;
  },
}));

describe("EditorPage geometry queries", () => {
  beforeEach(() => {
    clearCsrfToken();
    canvasSpy.geometryStatus = null;
    useEditorStore.getState().resetEditor();
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("loads geometry when the URL spells the project id differently from the server", async () => {
    const h = installFetch();
    renderEditor("/projects/PROJ-A");
    await screen.findByText("Alpha Stage");
    await waitFor(() => expect(h.requests.some((r) => r.includes("/geometry"))).toBe(true));
    expect(h.requests.some((r) => r.includes("/timeline"))).toBe(true);
  });

  it("retries only active failed stage geometry queries", async () => {
    const h = installFetch({ failGeometry: true });
    const { queryClient } = renderEditor();
    await screen.findByText("Alpha Stage");
    await waitFor(() => expect(canvasSpy.geometryStatus?.errorCount).toBe(1), { timeout: 8000 });

    let staleFetches = 0;
    const stale = queryClient.getQueryCache().build(queryClient, {
      queryKey: ["projects", "proj-a", "stage-geometry", "old-stage", 2, null, null, "medium"],
      queryFn: async () => {
        staleFetches += 1;
        return null;
      },
    });
    stale.setState({ status: "error", error: new Error("old"), errorUpdateCount: 1, fetchStatus: "idle" });
    const before = h.requests.filter((r) => r.includes("/geometry")).length;

    act(() => canvasSpy.geometryStatus?.onRetryFailed?.());
    await waitFor(() =>
      expect(h.requests.filter((r) => r.includes("/geometry")).length).toBeGreaterThan(before),
    );
    expect(staleFetches).toBe(0);
  }, 20_000);
});
