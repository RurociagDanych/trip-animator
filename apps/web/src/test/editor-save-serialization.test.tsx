import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearCsrfToken } from "../lib/api/client";
import { useEditorStore } from "../lib/state/editor-store";
import { installFetch, project, renderEditor, type Harness } from "./editor-route-fixtures";

vi.mock("../components/editor/EditorPlaybackDock", () => ({ EditorPlaybackDock: () => null }));

const sleep = (ms: number) => act(async () => void (await new Promise((r) => setTimeout(r, ms))));

async function startGatedSave(h: Harness) {
  act(() => useEditorStore.getState().setTitle("Edited A"));
  fireEvent.click(await screen.findByRole("button", { name: /Unsaved/ }));
  await waitFor(() => expect(h.patches.length).toBe(1));
  expect(useEditorStore.getState().isSaving).toBe(true);
}

describe("EditorPage save serialization and project switch", () => {
  beforeEach(() => {
    clearCsrfToken();
    useEditorStore.getState().resetEditor();
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sends one PATCH when leaving during an in-flight save and loads B afterwards", async () => {
    const h = installFetch({ gateAlphaPatch: true });
    const { router } = renderEditor();
    await screen.findByText("Alpha Stage");
    await startGatedSave(h);

    let navigation: Promise<void> = Promise.resolve();
    act(() => {
      navigation = router.navigate({ to: "/projects/$projectId", params: { projectId: "proj-b" } });
    });
    await sleep(100);
    expect(h.patches).toHaveLength(1);
    expect(h.requests.some((r) => r.includes("proj-b"))).toBe(false);

    await act(async () => {
      h.releaseAlphaPatch();
      await navigation;
    });
    await screen.findByText("Beta Stage");
    expect(h.patches.filter((p) => p.id === "proj-a")).toHaveLength(1);
    expect(h.patches[0]!.status).toBe(200);
  });

  it("saves an edit made inside the debounce on A to account page and back to A", async () => {
    const h = installFetch();
    const { router } = renderEditor();
    await screen.findByText("Alpha Stage");
    act(() => useEditorStore.getState().setTitle("Edited A"));
    await act(async () => {
      await router.navigate({ to: "/account" });
    });
    await sleep(1500);
    await act(async () => {
      await router.navigate({ to: "/projects/$projectId", params: { projectId: "proj-a" } });
    });
    await screen.findByText("Alpha Stage");
    await sleep(100);
    expect(h.patches).toHaveLength(1);
    expect(useEditorStore.getState().title).toBe("Edited A");
  });

  it.each([200, 409])(
    "leaves B untouched when the save of A resolves with %i after a store switch",
    async (status) => {
      const h = installFetch({ gateAlphaPatch: true });
      const { unmount } = renderEditor();
      await screen.findByText("Alpha Stage");
      await startGatedSave(h);
      unmount();

      act(() => {
        useEditorStore.getState().resetEditor();
        useEditorStore.getState().hydrateProject(project("proj-b", "Beta Stage"));
        useEditorStore.getState().setTitle("Edited B");
      });
      await act(async () => {
        h.releaseAlphaPatch(status);
        await new Promise((r) => setTimeout(r, 50));
      });

      const s = useEditorStore.getState();
      expect(s.projectId).toBe("proj-b");
      expect(s.revision).toBe(1);
      expect(s.hasUnsavedChanges).toBe(true);
      expect(s.conflictError).toBeNull();
    },
  );
});
