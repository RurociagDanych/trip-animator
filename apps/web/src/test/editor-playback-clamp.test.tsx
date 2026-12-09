import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EditorPlaybackDock } from "../components/editor/EditorPlaybackDock";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import { MAX_FRAME_DT_MS } from "../lib/playback-clock";
import { useEditorStore } from "../lib/state/editor-store";
import { type FakeRaf, installFakeRaf } from "./fake-raf";

vi.mock("../components/stage/TripStageCanvas", () => ({ TripStageCanvas: () => null }));
vi.mock("../components/charts/TelemetryChart", () => ({ TelemetryChart: () => null }));
vi.mock("../components/charts/StoryTrackStrip", () => ({ StoryTrackStrip: () => null }));
vi.mock("../components/stage/PhotoPreloadBar", () => ({ PhotoPreloadBar: () => null }));

const DURATION_S = 60;

function renderDock() {
  return render(
    <EditorPlaybackDock
      timelineStages={[]}
      spec={createDefaultRenderSpecV2()}
      matchedPhotos={[]}
      climbs={[]}
      chartPoints={[]}
      selectedStageId={null}
      pinModeActive={false}
      previewWatermark={false}
      effectiveDurationS={DURATION_S}
      geometryStatus={{ pendingCount: 0, errorCount: 0, onRetryFailed: () => {} }}
      projectTitle="Clamp"
      onMapPinClick={() => {}}
      onCancelPinMode={() => {}}
      onSelectStage={() => {}}
      onUpdateKeyframes={() => {}}
    />,
  );
}

describe("EditorPlaybackDock RAF loop", () => {
  let raf: FakeRaf;

  beforeEach(() => {
    raf = installFakeRaf();
    useEditorStore.setState({ currentTimeRatio: 0, isPlaying: false, playbackSpeed: 1 });
  });

  afterEach(() => {
    cleanup();
    raf.restore();
  });

  it("advances by at most the clamp after a long background gap", () => {
    renderDock();
    act(() => useEditorStore.getState().setPlaying(true));
    act(() => raf.step(16));
    const before = useEditorStore.getState().currentTimeRatio;
    act(() => raf.step(120_000));
    const jump = useEditorStore.getState().currentTimeRatio - before;
    expect(useEditorStore.getState().isPlaying).toBe(true);
    expect(jump).toBeLessThanOrEqual(MAX_FRAME_DT_MS / (DURATION_S * 1000) + 0.01);
    expect(jump).toBeGreaterThan(0);
  });

  it("stops once at the end of playback", () => {
    useEditorStore.setState({ currentTimeRatio: 0.999 });
    renderDock();
    act(() => useEditorStore.getState().setPlaying(true));
    act(() => raf.step(100));
    expect(useEditorStore.getState().currentTimeRatio).toBe(1);
    expect(useEditorStore.getState().isPlaying).toBe(false);
    expect(raf.pending()).toBe(0);
  });
});
