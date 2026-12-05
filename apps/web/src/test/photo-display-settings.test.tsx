import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { InspectorPanel, type InspectorPanelProps } from "../components/editor/InspectorPanel";
import { PhotoDisplaySettings } from "../components/editor/PhotoDisplaySettings";
import { StageSidebar, type StageSidebarProps } from "../components/editor/StageSidebar";
import { clearCsrfToken } from "../lib/api/client";
import {
  createDefaultRenderSpecV2,
  PHOTO_CARD_POSITIONS,
  type PhotoCardStyle,
  type RenderSpecV2,
} from "../lib/api/types";
import { useEditorStore, type InspectorSection } from "../lib/state/editor-store";
import { createAppRouter } from "../router";

const renderCounts = vi.hoisted(() => ({
  stageSidebar: 0,
  inspectorPanel: 0,
}));

vi.mock("../components/editor/StageSidebar", async () => {
  const actual = await vi.importActual<{
    StageSidebar: ComponentType<StageSidebarProps>;
  }>("../components/editor/StageSidebar");
  return {
    ...actual,
    StageSidebar: (props: StageSidebarProps) => {
      renderCounts.stageSidebar += 1;
      return <actual.StageSidebar {...props} />;
    },
  };
});

vi.mock("../components/editor/InspectorPanel", async () => {
  const actual = await vi.importActual<{
    InspectorPanel: ComponentType<InspectorPanelProps>;
  }>("../components/editor/InspectorPanel");
  return {
    ...actual,
    InspectorPanel: (props: InspectorPanelProps) => {
      renderCounts.inspectorPanel += 1;
      return <actual.InspectorPanel {...props} />;
    },
  };
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeSpec(overrides: Partial<RenderSpecV2> = {}): RenderSpecV2 {
  return {
    ...createDefaultRenderSpecV2(),
    ...overrides,
  };
}

describe("PhotoDisplaySettings", () => {
  it("exposes accessible group landmark, explicit htmlFor/id links, and toggles sub-controls", () => {
    const onUpdateSpec = vi.fn();
    const { rerender } = render(
      <PhotoDisplaySettings
        spec={makeSpec({ show_photos: true, photo_card_style: "polaroid" })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    const group = screen.getByRole("group", { name: "Photo display" });
    expect(group).toHaveAttribute("data-testid", "photo-display-settings");

    const showCheckbox = within(group).getByLabelText("Show photo stops") as HTMLInputElement;
    const styleSelect = within(group).getByLabelText("Photo card style") as HTMLSelectElement;
    const durationSlider = within(group).getByLabelText(
      "Photo display duration",
    ) as HTMLInputElement;
    const pauseCheckbox = within(group).getByLabelText(
      "Pause timeline on photos",
    ) as HTMLInputElement;

    for (const control of [showCheckbox, styleSelect, durationSlider, pauseCheckbox]) {
      expect(control.id).toBeTruthy();
      expect(group.querySelector(`label[for="${control.id}"]`)).not.toBeNull();
    }
    expect(styleSelect).not.toHaveAttribute("aria-label");

    fireEvent.click(showCheckbox);
    expect(onUpdateSpec).toHaveBeenCalledWith({ show_photos: false });

    rerender(
      <PhotoDisplaySettings
        spec={makeSpec({ show_photos: false, photo_card_style: "polaroid" })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    expect(screen.queryByLabelText("Photo card style")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Photo display duration")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Pause timeline on photos")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Group photos within (seconds)")).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Show photo stops"));
    expect(onUpdateSpec).toHaveBeenLastCalledWith({ show_photos: true });
  });

  it("supports all 4 photo card styles and updates duration slider with aria-valuetext", () => {
    const onUpdateSpec = vi.fn();
    const { rerender } = render(
      <PhotoDisplaySettings
        spec={makeSpec({ show_photos: true, photo_card_style: "corner", photo_display_seconds: 3.5 })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    const styleSelect = screen.getByLabelText("Photo card style") as HTMLSelectElement;
    const styles: readonly PhotoCardStyle[] = [
      "corner",
      "polaroid",
      "cinematic",
      "cinematic_stop",
    ];
    for (const style of styles) {
      fireEvent.change(styleSelect, { target: { value: style } });
      expect(onUpdateSpec).toHaveBeenCalledWith({ photo_card_style: style });
    }

    const durationSlider = screen.getByLabelText("Photo display duration") as HTMLInputElement;
    expect(durationSlider).toHaveAttribute("aria-valuetext", "3.5s");
    expect(screen.getByText("3.5s")).toBeInTheDocument();

    fireEvent.change(durationSlider, { target: { value: "6.5" } });
    expect(onUpdateSpec).toHaveBeenCalledWith({ photo_display_seconds: 6.5 });

    rerender(
      <PhotoDisplaySettings
        spec={makeSpec({ show_photos: true, photo_card_style: "corner", photo_display_seconds: 6.5 })}
        onUpdateSpec={onUpdateSpec}
      />,
    );
    expect(screen.getByLabelText("Photo display duration")).toHaveAttribute("aria-valuetext", "6.5s");
    expect(screen.getByText("6.5s")).toBeInTheDocument();
  });

  it("swaps pause checkbox and group gap input based on photo_card_style and clamps group gap", () => {
    const onUpdateSpec = vi.fn();
    const { rerender } = render(
      <PhotoDisplaySettings
        spec={makeSpec({
          show_photos: true,
          photo_card_style: "cinematic",
          pause_on_photo: false,
          photo_group_gap_seconds: 30,
        })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    const pauseCheckbox = screen.getByLabelText("Pause timeline on photos") as HTMLInputElement;
    expect(pauseCheckbox.checked).toBe(false);
    expect(screen.queryByLabelText("Group photos within (seconds)")).not.toBeInTheDocument();

    fireEvent.click(pauseCheckbox);
    expect(onUpdateSpec).toHaveBeenCalledWith({ pause_on_photo: true });

    onUpdateSpec.mockClear();
    rerender(
      <PhotoDisplaySettings
        spec={makeSpec({
          show_photos: true,
          photo_card_style: "cinematic_stop",
          pause_on_photo: false,
          photo_group_gap_seconds: 30,
        })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    expect(screen.queryByLabelText("Pause timeline on photos")).not.toBeInTheDocument();
    const gapInput = screen.getByLabelText("Group photos within (seconds)") as HTMLInputElement;
    expect(gapInput.id).toBeTruthy();
    expect(document.querySelector(`label[for="${gapInput.id}"]`)).not.toBeNull();

    fireEvent.change(gapInput, { target: { value: "-10" } });
    expect(onUpdateSpec).toHaveBeenLastCalledWith({ photo_group_gap_seconds: 0 });

    fireEvent.change(gapInput, { target: { value: "240" } });
    expect(onUpdateSpec).toHaveBeenLastCalledWith({ photo_group_gap_seconds: 180 });

    fireEvent.change(gapInput, { target: { value: "45.5" } });
    expect(onUpdateSpec).toHaveBeenLastCalledWith({ photo_group_gap_seconds: 45.5 });

    onUpdateSpec.mockClear();
    fireEvent.change(gapInput, { target: { value: "" } });
    expect(onUpdateSpec).not.toHaveBeenCalled();
  });

  it("exposes photo card size and position controls, supports reset, and hides them for cinematic_stop", () => {
    const onUpdateSpec = vi.fn();
    const { rerender } = render(
      <PhotoDisplaySettings
        spec={makeSpec({
          show_photos: true,
          photo_card_style: "corner",
          photo_card_scale: 1.0,
          photo_card_position: "auto",
        })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    const group = screen.getByRole("group", { name: "Photo display" });
    const sizeSlider = within(group).getByLabelText("Photo card size") as HTMLInputElement;
    const positionSelect = within(group).getByLabelText("Photo card position") as HTMLSelectElement;

    for (const control of [sizeSlider, positionSelect]) {
      expect(control.id).toBeTruthy();
      expect(group.querySelector(`label[for="${control.id}"]`)).not.toBeNull();
    }
    expect(sizeSlider).toHaveAttribute("min", "0.75");
    expect(sizeSlider).toHaveAttribute("max", "1.75");
    expect(sizeSlider).toHaveAttribute("step", "0.05");
    expect(sizeSlider).toHaveAttribute("aria-valuetext", "1.00×");
    expect(screen.getByText("1.00×")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reset photo card size" })).not.toBeInTheDocument();

    fireEvent.change(sizeSlider, { target: { value: "1.45" } });
    expect(onUpdateSpec).toHaveBeenCalledWith({ photo_card_scale: 1.45 });

    for (const pos of PHOTO_CARD_POSITIONS) {
      fireEvent.change(positionSelect, { target: { value: pos } });
      expect(onUpdateSpec).toHaveBeenLastCalledWith({ photo_card_position: pos });
    }

    onUpdateSpec.mockClear();
    rerender(
      <PhotoDisplaySettings
        spec={makeSpec({
          show_photos: true,
          photo_card_style: "polaroid",
          photo_card_scale: 1.45,
          photo_card_position: "top-center",
        })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    expect(screen.getByLabelText("Photo card size")).toHaveAttribute("aria-valuetext", "1.45×");
    expect(screen.getByText("1.45×")).toBeInTheDocument();
    const resetButton = screen.getByRole("button", { name: "Reset photo card size" });
    fireEvent.click(resetButton);
    expect(onUpdateSpec).toHaveBeenCalledWith({ photo_card_scale: 1.0 }, null);

    rerender(
      <PhotoDisplaySettings
        spec={makeSpec({
          show_photos: true,
          photo_card_style: "cinematic_stop",
          photo_card_scale: 1.45,
          photo_card_position: "top-center",
        })}
        onUpdateSpec={onUpdateSpec}
      />,
    );

    expect(screen.queryByLabelText("Photo card size")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Photo card position")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reset photo card size" })).not.toBeInTheDocument();
  });
});

describe("StageSidebar photo display integration", () => {
  function baseSidebarProps(overrides: Partial<StageSidebarProps> = {}): StageSidebarProps {
    return {
      projectId: "proj-1",
      stages: [],
      spec: makeSpec({ show_photos: true, photo_card_style: "polaroid" }),
      selectedStageId: null,
      stravaConnected: false,
      photos: [],
      matchedPhotos: [],
      activeTab: "photos",
      onSelectStage: vi.fn(),
      onStagesMutated: vi.fn(),
      onStageColorChange: vi.fn(),
      onStageTransitionChange: vi.fn(),
      onOpenStravaModal: vi.fn(),
      ...overrides,
    };
  }

  function renderStageSidebar(overrides: Partial<StageSidebarProps> = {}) {
    const props = baseSidebarProps(overrides);
    const rootRoute = createRootRoute({
      component: () => <StageSidebar {...props} />,
    });
    const router = createRouter({
      routeTree: rootRoute,
      history: createMemoryHistory({ initialEntries: ["/"] }),
    });
    return render(<RouterProvider router={router} />);
  }

  it("renders PhotoDisplaySettings above PhotoStopsSection in Photos tab and forwards updates", async () => {
    const onUpdateSpec = vi.fn();
    renderStageSidebar({ onUpdateSpec });

    const settingsSection = await screen.findByTestId("photo-display-settings");
    const stopsSection = screen.getByRole("region", { name: "Photo stops" });
    expect(
      settingsSection.compareDocumentPosition(stopsSection) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Photo card style"), {
      target: { value: "cinematic_stop" },
    });
    expect(onUpdateSpec).toHaveBeenCalledWith({ photo_card_style: "cinematic_stop" });
  });

  it("hides PhotoDisplaySettings in Stages tab", async () => {
    renderStageSidebar({ activeTab: "stages", onUpdateSpec: vi.fn() });

    await screen.findByRole("tab", { name: /Stages/i });
    expect(screen.queryByTestId("photo-display-settings")).not.toBeInTheDocument();
  });

  it("renders PhotoStopsSection cleanly without dead controls when onUpdateSpec is omitted", async () => {
    renderStageSidebar({ activeTab: "photos", onUpdateSpec: undefined });

    expect(await screen.findByRole("region", { name: "Photo stops" })).toBeInTheDocument();
    expect(screen.queryByTestId("photo-display-settings")).not.toBeInTheDocument();
  });
});

describe("InspectorPanel photo settings removal regression", () => {
  const forbiddenPhotoLabels = [
    "Show photo stops",
    "Photo card style",
    "Photo display duration",
    "Group photos within (seconds)",
    "Pause timeline on photos",
  ] as const;

  it("omits all photo display controls across route, camera, hud, and export tabs while keeping route overlays", () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const sections: readonly InspectorSection[] = ["route", "camera", "hud", "export"];

    for (const style of ["polaroid", "cinematic_stop"] as const) {
      const spec = makeSpec({ show_photos: true, photo_card_style: style });
      for (const section of sections) {
        const { unmount } = render(
          <QueryClientProvider client={queryClient}>
            <InspectorPanel
              projectId="proj-1"
              section={section}
              spec={spec}
              stageCount={2}
              currentProgress={0.25}
              onSelectSection={vi.fn()}
              onUpdateSpec={vi.fn()}
              onUpdateHud={vi.fn()}
              onFlushSave={async () => true}
            />
          </QueryClientProvider>,
        );

        for (const label of forbiddenPhotoLabels) {
          expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
        }
        expect(screen.queryByTestId("photo-display-settings")).not.toBeInTheDocument();

        if (section === "route") {
          expect(screen.getByLabelText("Show overnight / transition stops")).toBeInTheDocument();
          expect(screen.getByLabelText("Show summit callouts")).toBeInTheDocument();
          expect(screen.getByLabelText("Show transfer arcs (>2 km gaps)")).toBeInTheDocument();
        }
        unmount();
      }
    }
  });
});

describe("EditorPage Photos tab store integration and 60Hz playback isolation", () => {
  beforeEach(() => {
    clearCsrfToken();
    renderCounts.stageSidebar = 0;
    renderCounts.inspectorPanel = 0;
    useEditorStore.setState({
      projectId: null,
      currentTimeRatio: 0,
      isPlaying: false,
      playbackSpeed: 1,
      previewWatermark: false,
      sidebarTab: "stages",
      hasUnsavedChanges: false,
      undoStack: [],
      redoStack: [],
      lastHistoryAt: 0,
      lastHistoryKey: null,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("updates store spec, sets unsaved flag, supports coalesced undo/redo, and incurs 0 re-renders on playback ticks", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input instanceof Request ? input.url : "";
      if (url.includes("/api/v1/auth/me")) {
        return jsonResponse({
          user: {
            id: "u-1",
            email: "dev@trip-animator.local",
            display_name: "Developer",
            strava_connected: false,
          },
          csrf_token: "csrf-photo-settings",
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
      if (url.endsWith("/api/v1/projects/proj-photo-settings")) {
        return jsonResponse({
          id: "proj-photo-settings",
          title: "Photo Settings Trip",
          revision: 1,
          stage_count: 1,
          total_distance_m: 10_000,
          settings: makeSpec({
            show_photos: true,
            photo_card_style: "corner",
            photo_display_seconds: 3,
            photo_group_gap_seconds: 30,
            pause_on_photo: false,
          }),
          share_enabled: false,
          share_slug: null,
          share_created_at: null,
          created_at: "2001-06-14T08:00:00Z",
          updated_at: "2001-06-14T08:00:00Z",
          stages: [
            {
              id: "s-photo-1",
              project_id: "proj-photo-settings",
              source_type: "gpx",
              activity_type: "cycling",
              external_source_id: null,
              strava_activity_id: null,
              name: "Alpine Stage 1",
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
        });
      }
      if (url.includes("/stages/s-photo-1/geometry")) {
        return jsonResponse({
          type: "Feature",
          id: "s-photo-1",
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
            stage_id: "s-photo-1",
            name: "Alpine Stage 1",
            day_index: 1,
            stage_order: 0,
            source_type: "gpx",
            distance_m: 10_000,
            elevation_gain_m: 300,
          },
        });
      }
      if (url.includes("/telemetry/chart")) {
        return jsonResponse({
          project_id: "proj-photo-settings",
          total_distance_m: 10_000,
          points: [
            { cum_dist_m: 0, elev_m: 100, speed_mps: 6, grade_pct: 2, hr_bpm: 130, watts: 200 },
            { cum_dist_m: 10_000, elev_m: 400, speed_mps: 5, grade_pct: 4, hr_bpm: 160, watts: 280 },
          ],
        });
      }
      if (url.includes("/telemetry/kpis")) {
        return jsonResponse({
          project_id: "proj-photo-settings",
          stage_count: 1,
          total_distance_m: 10_000,
          total_elevation_gain_m: 300,
          total_moving_seconds: 1800,
          stages: [],
        });
      }
      if (url.includes("/telemetry/highlights")) {
        return jsonResponse({
          project_id: "proj-photo-settings",
          climbs: [],
          splits: [],
          dwell_stops: [],
          peak_efforts: [],
          geo_context: [],
        });
      }
      if (url.includes("/photos")) {
        return jsonResponse([]);
      }
      if (url.includes("/renders")) {
        return jsonResponse([]);
      }
      return jsonResponse({});
    });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const history = createMemoryHistory({ initialEntries: ["/projects/proj-photo-settings"] });
    const router = createAppRouter(history);
    render(<App router={router} queryClient={queryClient} />);

    expect(await screen.findByText("Alpine Stage 1")).toBeInTheDocument();
    await screen.findByLabelText("Timeline scrubber");

    fireEvent.click(screen.getByRole("tab", { name: /Photos/i }));
    const styleSelect = await screen.findByLabelText("Photo card style");

    fireEvent.change(styleSelect, { target: { value: "cinematic_stop" } });
    expect(useEditorStore.getState().spec.photo_card_style).toBe("cinematic_stop");
    expect(useEditorStore.getState().hasUnsavedChanges).toBe(true);
    expect(useEditorStore.getState().undoStack).toHaveLength(1);

    const durationSlider = screen.getByLabelText("Photo display duration");
    fireEvent.change(durationSlider, { target: { value: "4.5" } });
    fireEvent.change(durationSlider, { target: { value: "6" } });
    expect(useEditorStore.getState().spec.photo_display_seconds).toBe(6);
    expect(useEditorStore.getState().undoStack).toHaveLength(2);

    act(() => {
      useEditorStore.getState().undo();
    });
    expect(useEditorStore.getState().spec.photo_display_seconds).toBe(3);
    expect(useEditorStore.getState().spec.photo_card_style).toBe("cinematic_stop");

    act(() => {
      useEditorStore.getState().redo();
    });
    expect(useEditorStore.getState().spec.photo_display_seconds).toBe(6);

    await act(async () => {
      await Promise.resolve();
    });

    renderCounts.stageSidebar = 0;
    renderCounts.inspectorPanel = 0;

    for (const ratio of [0.1, 0.25, 0.5, 0.75]) {
      act(() => {
        useEditorStore.getState().setCurrentTimeRatio(ratio);
      });
    }

    expect(renderCounts.stageSidebar).toBe(0);
    expect(renderCounts.inspectorPanel).toBe(0);
  });
});
