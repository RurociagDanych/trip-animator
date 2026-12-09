import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearCsrfToken } from "../lib/api/client";
import { useEditorStore } from "../lib/state/editor-store";
import { jsonResponse, project, renderEditor } from "./editor-route-fixtures";

vi.mock("../components/editor/EditorPlaybackDock", () => ({ EditorPlaybackDock: () => null }));

const sleep = (ms: number) => act(async () => void (await new Promise((r) => setTimeout(r, ms))));
const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

function installServer(opts: { patchRevision?: (serverRevision: number) => number } = {}) {
  const server = { revision: 1, title: "Title proj-a" };
  const state = { slow: false, log: [] as string[] };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
    const method = init?.method ?? "GET";
    if (url.includes("/api/v1/auth/me")) {
      return jsonResponse({
        user: { id: "u-1", email: "dev@x", display_name: "Dev", strava_connected: false },
        csrf_token: "csrf-memo",
        dev_auth_enabled: true,
      });
    }
    const m = /\/api\/v1\/projects\/proj-a(\/[^?]*)?/i.exec(url);
    if (!m) return jsonResponse({});
    const rest = m[1] ?? "";
    if (rest === "" && method === "PATCH") {
      const body = JSON.parse(String(init?.body ?? "{}")) as { revision: number; title: string };
      const ok = body.revision === server.revision;
      if (state.slow) await delay(ok ? 500 : 600);
      state.log.push(`PATCH rev=${body.revision} -> ${ok ? 200 : 409}`);
      if (!ok) return jsonResponse({ detail: "Revision conflict" }, 409);
      server.title = body.title;
      server.revision = opts.patchRevision ? opts.patchRevision(server.revision) : server.revision + 1;
      return jsonResponse({ ...project("proj-a", "Alpha Stage", server.revision), title: server.title });
    }
    if (rest === "") {
      if (state.slow) await delay(1000);
      return jsonResponse({ ...project("proj-a", "Alpha Stage", server.revision), title: server.title });
    }
    if (rest.includes("/photos") || rest.includes("/renders")) return jsonResponse([]);
    return jsonResponse({});
  });
  return { server, state };
}

describe("EditorPage review round 2", () => {
  beforeEach(() => {
    clearCsrfToken();
    useEditorStore.getState().resetEditor();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("clears the conflict and does not prompt after an overwrite races the re-armed autosave", async () => {
    const { server, state } = installServer();
    const { router } = renderEditor();
    await screen.findByText("Alpha Stage");
    server.revision = 5;
    act(() => useEditorStore.getState().setTitle("Mine"));
    fireEvent.click(await screen.findByRole("button", { name: /Unsaved/ }));
    await waitFor(() => expect(useEditorStore.getState().conflictError).not.toBeNull());
    state.slow = true;
    fireEvent.click(screen.getByRole("button", { name: /Overwrite with my edits/ }));
    await sleep(2500);

    const s = useEditorStore.getState();
    expect(s.conflictError).toBeNull();
    expect(s.hasUnsavedChanges).toBe(false);
    expect(s.revision).toBe(6);
    expect(server.title).toBe("Mine");
    expect(state.log.filter((l) => l.endsWith("409")).length).toBe(1);

    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    act(() => {
      void router.navigate({ to: "/account" });
    });
    await sleep(300);
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(router.state.location.pathname).toBe("/account");
  }, 20_000);
});
