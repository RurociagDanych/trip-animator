import { act, render, screen, within } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type ClimbHighlightOut,
} from "../lib/api/types";
import {
  estimateChapterCardSize,
  projectLngLatToScreen,
  rectsIntersect,
  scaleViewportPadding,
  solveStageLayout,
  type Rect,
} from "../lib/geo/layout";
import { computeAdaptiveFollowCamera, evaluateTimeline, type TimelinePoint, type TimelineStage } from "../lib/geo/timeline";
import type { ActivePhotoDisplay, MatchedPhoto } from "../lib/geo/photos";
import { DOM_PIN_LABEL_METRICS, estimateClimbCalloutWidth } from "../lib/geo/climb-names";
import { TripStageCanvas, type TripStageCanvasHandle } from "../components/stage/TripStageCanvas";

interface JumpToCall {
  center?: [number, number] | { lng: number; lat: number };
  zoom?: number;
  pitch?: number;
  bearing?: number;
  padding?: { top: number; bottom: number; left: number; right: number };
}

const mockState = vi.hoisted(() => ({
  jumpToCalls: [] as JumpToCall[],
  cameraForBoundsCalls: [] as { padding?: { top: number; bottom: number; left: number; right: number } }[],
  solveInputs: [] as unknown[],
  setPixelRatioCalls: [] as number[],
  mapCanvasSize: [960, 540] as [number, number],
  deckDrawingBufferSize: [960, 540] as [number, number],
  setDrawingBufferSizeCalls: [] as Array<[number, number]>,
  deckRedrawCalls: [] as Array<string | undefined>,
  mapInitOptions: [] as Record<string, unknown>[],
  cameraForBoundsZoom: 10.5,
  cameraForBoundsCenter: [0.55, 0.25] as [number, number],
  zoom: 10.5,
  center: [0.55, 0.25] as [number, number],
  pitch: 0,
  bearing: 0,
  loaded: true,
  areTilesLoaded: true,
  deckInitialized: true,
  placementDirty: false,
  placementStale: false,
  placementDone: true,
  activeTerrain: null as unknown,
  terrainDepthDirty: false,
  emitIdleOnRender: false,
  moveOnCount: 0,
  idleOnceCount: 0,
  redrawCount: 0,
  callOrder: [] as string[],
  needsRedrawCalls: [] as Array<{ clearRedrawFlags?: boolean } | undefined>,
  setTerrainCalls: [] as unknown[],
  emit: null as ((event: string) => void) | null,
}));

vi.mock(import("../lib/geo/settlement-labels"), async (importOriginal) => ({
  ...(await importOriginal()),
  createSettlementLabelController: (options: { onLayersChanged?: () => void }) => {
    let enabled = false;
    return {
      setEnabled: (next: boolean) => {
        if (next !== enabled) {
          enabled = next;
          options.onLayersChanged?.();
        }
      },
      syncViewport: async () => {},
      waitForSync: async () => {},
      handleStyleLoad: () => {},
      dispose: () => {},
    };
  },
}));

vi.mock(import("../lib/geo/layout"), async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    solveStageLayout: (input: Parameters<typeof actual.solveStageLayout>[0]) => {
      mockState.solveInputs.push(input);
      return actual.solveStageLayout(input);
    },
  };
});

vi.mock("maplibre-gl", () => {
  class MockMap {
    private listeners = new Map<string, Set<(...args: unknown[]) => void>>();

    constructor(options?: Record<string, unknown>) {
      if (options) {
        mockState.mapInitOptions.push(options);
      }
      mockState.emit = (event: string) => {
        for (const cb of [...(this.listeners.get(event) ?? [])]) {
          cb();
        }
      };
    }

    get _placementDirty() {
      return mockState.placementDirty;
    }
    style = {
      placement: {
        get stale() {
          return mockState.placementStale;
        },
      },
      pauseablePlacement: {
        isDone() {
          return mockState.placementDone;
        },
      },
    };
    painter = {
      terrainFacilitator: {
        get depthDirty() {
          return mockState.terrainDepthDirty;
        },
        set depthDirty(value: boolean) {
          mockState.terrainDepthDirty = value;
        },
      },
    };
    setStyle() {}
    addControl() {}
    removeControl() {}
    isStyleLoaded() {
      return true;
    }
    loaded() {
      return mockState.loaded;
    }
    areTilesLoaded() {
      return mockState.areTilesLoaded;
    }
    getStyle() {
      return { sources: {}, layers: [] };
    }
    getLayer() {
      return undefined;
    }
    addLayer() {}
    setLayoutProperty() {}
    getSource() {
      return undefined;
    }
    addSource() {}
    getTerrain() {
      return mockState.activeTerrain;
    }
    setTerrain(terrain: unknown) {
      mockState.activeTerrain = terrain;
      mockState.setTerrainCalls.push(terrain);
    }
    setSky() {}
    getContainer() {
      return { clientWidth: 1280, clientHeight: 720 };
    }
    setPadding() {}
    cameraForBounds(_bounds: unknown, options: { padding?: { top: number; bottom: number; left: number; right: number } }) {
      mockState.cameraForBoundsCalls.push(options);
      return {
        center: mockState.cameraForBoundsCenter,
        zoom: mockState.cameraForBoundsZoom,
      };
    }
    fitBounds() {}
    jumpTo(opts: JumpToCall) {
      mockState.jumpToCalls.push(opts);
      if (opts.zoom !== undefined) mockState.zoom = opts.zoom;
      if (opts.pitch !== undefined) mockState.pitch = opts.pitch;
      if (opts.bearing !== undefined) mockState.bearing = opts.bearing;
      if (opts.center) {
        mockState.center = Array.isArray(opts.center)
          ? opts.center
          : [opts.center.lng, opts.center.lat];
      }
      mockState.emit?.("move");
    }
    getCenter() {
      return { lng: mockState.center[0], lat: mockState.center[1] };
    }
    getZoom() {
      return mockState.zoom;
    }
    getPitch() {
      return mockState.pitch;
    }
    getBearing() {
      return mockState.bearing;
    }
    triggerRepaint() {
      mockState.callOrder.push("map.triggerRepaint");
      requestAnimationFrame(() => {
        mockState.emit?.("render");
        if (mockState.emitIdleOnRender) {
          mockState.emit?.("idle");
        }
      });
    }
    redraw() {
      mockState.callOrder.push("map.redraw");
      mockState.redrawCount += 1;
      mockState.emit?.("render");
    }
    project(lngLat: [number, number]) {
      return {
        x: 640 + (lngLat[0] - mockState.center[0]) * 500,
        y: 360 - (lngLat[1] - mockState.center[1]) * 500,
      };
    }
    on(event: string, cb: (...args: unknown[]) => void) {
      if (event === "move") {
        mockState.moveOnCount += 1;
      }
      if (!this.listeners.has(event)) {
        this.listeners.set(event, new Set());
      }
      this.listeners.get(event)!.add(cb);
    }
    off(event: string, cb: (...args: unknown[]) => void) {
      this.listeners.get(event)?.delete(cb);
    }
    once(event: string, cb: (...args: unknown[]) => void) {
      if (event === "idle") {
        mockState.idleOnceCount += 1;
      }
      const wrapped = (...args: unknown[]) => {
        this.off(event, wrapped);
        cb(...args);
      };
      this.on(event, wrapped);
    }
    getCanvas() {
      return {
        get width() {
          return mockState.mapCanvasSize[0];
        },
        get height() {
          return mockState.mapCanvasSize[1];
        },
      };
    }
    resize() {}
    setPixelRatio(ratio: number) {
      mockState.setPixelRatioCalls.push(ratio);
      mockState.mapCanvasSize = [Math.floor(960 * ratio), Math.floor(540 * ratio)];
      mockState.emit?.("move");
    }
    remove() {
      this.listeners.clear();
    }
  }

  return {
    default: { Map: MockMap },
    Map: MockMap,
  };
});

vi.mock("@deck.gl/mapbox", () => {
  class MockMapboxOverlay {
    _deck = {
      get isInitialized() {
        return mockState.deckInitialized;
      },
      device: {
        canvasContext: {
          getDrawingBufferSize: (): [number, number] => [
            mockState.deckDrawingBufferSize[0],
            mockState.deckDrawingBufferSize[1],
          ],
          setDrawingBufferSize: (width: number, height: number) => {
            mockState.deckDrawingBufferSize = [width, height];
            mockState.setDrawingBufferSizeCalls.push([width, height]);
          },
        },
      },
      layerManager: {
        updateLayers: () => {
          mockState.callOrder.push("deck.updateLayers");
        },
      },
      needsRedraw: (opts?: { clearRedrawFlags?: boolean }) => {
        mockState.needsRedrawCalls.push(opts);
        mockState.callOrder.push("deck.needsRedraw");
      },
      redraw: (reason?: string) => {
        mockState.deckRedrawCalls.push(reason);
      },
    };
    setProps() {}
    finalize() {}
  }
  return {
    MapboxOverlay: MockMapboxOverlay,
  };
});

function makePoint(
  lon: number,
  lat: number,
  cumDistM: number,
  elapsedS: number,
  gradePct = 4,
): TimelinePoint {
  return {
    lat,
    lon,
    lonUnwrapped: lon,
    elevM: 1200 + cumDistM * 0.04,
    cumDistM,
    globalDistM: cumDistM,
    speedMps: 5,
    gradePct,
    elapsedS,
    globalElapsedS: elapsedS,
    tsUtcMs: 1_750_000_000_000 + elapsedS * 1000,
    segmentIdx: 0,
  };
}

function makeStage(): TimelineStage {
  return {
    id: "stage-canvas-1",
    name: "Fictional Grid Stage",
    dayIndex: 1,
    stageOrder: 0,
    activityType: "cycling",
    color: "#38bdf8",
    transition: "none",
    distanceM: 20_000,
    elevationGainM: 800,
    movingSeconds: 3600,
    elapsedSeconds: 3600,
    hasTimestamps: true,
    points: [
      makePoint(0.45, 0.22, 0, 0, 2),
      makePoint(0.55, 0.25, 10_000, 1800, 7),
      makePoint(0.65, 0.28, 20_000, 3600, 11),
    ],
  };
}

function makeClimbs(): ClimbHighlightOut[] {
  return [
    {
      id: "climb-1",
      stage_id: "stage-canvas-1",
      name: "Fictional Col Alpha",
      summit_name: "Fictional Alpha",
      category: "Cat 1",
      start_dist_m: 17000,
      end_dist_m: 18500,
      start_progress: 0.85,
      end_progress: 0.925,
      summit_progress: 0.9,
      summit_lat: 0.274,
      summit_lon: 0.632,
      summit_elev_m: 1560,
      distance_m: 1500,
      elevation_gain_m: 180,
      avg_grade_pct: 6.0,
      max_grade_pct: 10.5,
      fiets_score: 5.5,
    },
    {
      id: "climb-2",
      stage_id: "stage-canvas-1",
      name: "Fictional Col Beta",
      summit_name: "Fictional Beta",
      category: "HC",
      start_dist_m: 18600,
      end_dist_m: 19600,
      start_progress: 0.93,
      end_progress: 0.98,
      summit_progress: 0.94,
      summit_lat: 0.278,
      summit_lon: 0.644,
      summit_elev_m: 1920,
      distance_m: 1000,
      elevation_gain_m: 140,
      avg_grade_pct: 8.0,
      max_grade_pct: 13.0,
      fiets_score: 8.4,
    },
  ];
}

function parsePxRect(el: HTMLElement): Rect {
  return {
    x: parseFloat(el.style.left),
    y: parseFloat(el.style.top),
    width: parseFloat(el.style.width),
    height: parseFloat(el.style.height),
  };
}

describe("TripStageCanvas WebGL wiring (canvas.test.tsx)", () => {
  const originalWebGL2 = globalThis.WebGL2RenderingContext;

  beforeEach(() => {
    mockState.jumpToCalls = [];
    mockState.cameraForBoundsCalls = [];
    mockState.solveInputs = [];
    mockState.setPixelRatioCalls = [];
    mockState.mapCanvasSize = [960, 540];
    mockState.deckDrawingBufferSize = [960, 540];
    mockState.setDrawingBufferSizeCalls = [];
    mockState.deckRedrawCalls = [];
    mockState.mapInitOptions = [];
    mockState.cameraForBoundsZoom = 10.5;
    mockState.cameraForBoundsCenter = [0.55, 0.25];
    mockState.zoom = 10.5;
    mockState.center = [0.55, 0.25];
    mockState.pitch = 0;
    mockState.bearing = 0;
    mockState.loaded = true;
    mockState.areTilesLoaded = true;
    mockState.deckInitialized = true;
    mockState.placementDirty = false;
    mockState.placementStale = false;
    mockState.placementDone = true;
    mockState.activeTerrain = null;
    mockState.terrainDepthDirty = false;
    mockState.emitIdleOnRender = false;
    mockState.moveOnCount = 0;
    mockState.idleOnceCount = 0;
    mockState.redrawCount = 0;
    mockState.callOrder = [];
    mockState.needsRedrawCalls = [];
    mockState.setTerrainCalls = [];
    mockState.emit = null;

    globalThis.WebGL2RenderingContext = class {} as typeof WebGL2RenderingContext;
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(((contextId: string) => {
      if (contextId === "webgl2" || contextId === "webgl" || contextId === "experimental-webgl") {
        return {} as WebGL2RenderingContext;
      }
      return null;
    }) as typeof HTMLCanvasElement.prototype.getContext);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    if (originalWebGL2 === undefined) {
      delete (globalThis as { WebGL2RenderingContext?: unknown }).WebGL2RenderingContext;
    } else {
      globalThis.WebGL2RenderingContext = originalWebGL2;
    }
  });

  it("applies keyframe zoom_offset to data-follow-zoom and map.jumpTo in follow-marker and fit-track modes", () => {
    const stage = makeStage();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.follow_zoom_mode = "adaptive";
    spec.camera_keyframes = [
      {
        progress: 0.5,
        camera_mode: "follow-marker",
        camera_preset: "flat",
        pitch_deg: 0,
        bearing_offset_deg: 0,
        zoom_offset: 2.0,
        speed_multiplier: 1.0,
        label: "Zoom In",
      },
    ];

    const baseAdaptive = computeAdaptiveFollowCamera([stage], spec, 0.5, {
      viewportWidth: 1280,
      viewportHeight: 720,
      durationS: 20,
      travelDurationS: 20,
      isPreview: false,
    });

    const { rerender } = render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const frame = screen.getByTestId("deterministic-map-frame");
    const expectedFollowZoom = Math.min(18, Math.max(3, baseAdaptive.zoom + 2.0));
    expect(Number(frame.getAttribute("data-follow-zoom"))).toBeCloseTo(expectedFollowZoom, 3);
    const lastFollowJump = mockState.jumpToCalls[mockState.jumpToCalls.length - 1];
    expect(lastFollowJump?.zoom).toBeCloseTo(expectedFollowZoom, 3);

    mockState.jumpToCalls = [];
    const fitSpec = {
      ...spec,
      camera_mode: "fit-track" as const,
      camera_keyframes: [
        {
          ...spec.camera_keyframes[0]!,
          camera_mode: "fit-track" as const,
          zoom_offset: 1.5,
        },
      ],
    };

    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={fitSpec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const fitJump = mockState.jumpToCalls.find((c) => c.zoom !== undefined);
    expect(fitJump?.zoom).toBeCloseTo(10.5 + 1.5, 3);
  });

  it("positions color-by-legend using layout.colorLegend.rect and avoids HUD overlap", () => {
    const stage = makeStage();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.color_by = "grade";
    spec.statistics_panels[0]!.enabled = true;
    spec.statistics_panels[0]!.position = "top";

    const evaluated = evaluateTimeline([stage], spec, 0.5, { durationS: 20, isPreview: false });
    const expectedLayout = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      isPreview: false,
      hasActivePhoto: false,
      travelDurationS: 20,
    });

    render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const legend = screen.getByTestId("color-by-legend");
    expect(legend.style.left).toBe(`${expectedLayout.colorLegend!.rect.x}px`);
    expect(legend.style.top).toBe(`${expectedLayout.colorLegend!.rect.y}px`);
    expect(legend.style.maxWidth).toBe(`${expectedLayout.colorLegend!.rect.width}px`);

    expect(expectedLayout.huds[0]).not.toBeNull();
    expect(rectsIntersect(expectedLayout.colorLegend!.rect, expectedLayout.huds[0]!.rect)).toBe(false);
  });

  it("renders one HUD per statistics panel at the solved slots", () => {
    const stage = makeStage();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.statistics_panels = [
      { ...createDefaultStatisticsPanelConfig(), position: "top", metrics: ["speed"] },
      { ...createDefaultStatisticsPanelConfig(), position: "bottom", metrics: ["elevation"] },
    ];

    const evaluated = evaluateTimeline([stage], spec, 0.5, { durationS: 20, isPreview: false });
    const expectedLayout = solveStageLayout({
      stages: [stage],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      isPreview: false,
      hasActivePhoto: false,
      travelDurationS: 20,
    });

    render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const huds = screen.getAllByTestId("statistics-hud");
    expect(huds).toHaveLength(2);
    expect(huds.map((hud) => hud.getAttribute("data-hud-position"))).toEqual(["top", "bottom"]);
    expect(huds[0]!.style.top).toBe(`${expectedLayout.huds[0]!.rect.y}px`);
    expect(huds[1]!.style.top).toBe(`${expectedLayout.huds[1]!.rect.y}px`);
    expect(huds[0]).toHaveTextContent("Speed");
    expect(huds[1]).toHaveTextContent("Elevation");
  });

  it("shows the activity chip only in the first enabled statistics panel", () => {
    const stage = makeStage();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.statistics_panels = [
      { ...createDefaultStatisticsPanelConfig(), position: "top", metrics: ["speed"] },
      { ...createDefaultStatisticsPanelConfig(), position: "bottom", metrics: ["elevation"] },
    ];
    const props = {
      stages: [stage],
      progressRatio: 0.5,
      durationS: 20,
      travelDurationS: 20,
      renderMode: "deterministic" as const,
      exactSize: { width: 1280, height: 720 },
    };

    const { rerender } = render(<TripStageCanvas {...props} spec={spec} />);
    let huds = screen.getAllByTestId("statistics-hud");
    expect(screen.getAllByTestId("hud-activity-chip")).toHaveLength(1);
    expect(within(huds[0]!).queryByTestId("hud-activity-chip")).not.toBeNull();
    expect(within(huds[1]!).queryByTestId("hud-activity-chip")).toBeNull();

    const firstDisabled = {
      ...spec,
      statistics_panels: [{ ...spec.statistics_panels[0]!, enabled: false }, spec.statistics_panels[1]!],
    };
    rerender(<TripStageCanvas {...props} spec={firstDisabled} />);
    huds = screen.getAllByTestId("statistics-hud");
    expect(huds).toHaveLength(1);
    expect(screen.getAllByTestId("hud-activity-chip")).toHaveLength(1);
    expect(within(huds[0]!).queryByTestId("hud-activity-chip")).not.toBeNull();
  });

  it("renders non-overlapping climb callouts and SVG leader lines in both follow-marker and fit-track modes, and hides them when disabled", () => {
    const stage = makeStage();
    const climbs = makeClimbs();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.show_climb_callouts = true;

    const { rerender } = render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.95}
        durationS={20}
        travelDurationS={20}
        climbs={climbs}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    expect(screen.getByTestId("climb-callout-leaders")).toBeInTheDocument();
    const followLeader1 = screen.getByTestId("climb-leader-climb-1");
    const followLeader2 = screen.getByTestId("climb-leader-climb-2");
    expect(followLeader1.tagName.toLowerCase()).toBe("line");
    expect(followLeader2.tagName.toLowerCase()).toBe("line");

    const followPill1 = parsePxRect(screen.getByTestId("climb-callout-climb-1"));
    const followPill2 = parsePxRect(screen.getByTestId("climb-callout-climb-2"));
    expect(rectsIntersect(followPill1, followPill2)).toBe(false);

    const fitSpec = { ...spec, camera_mode: "fit-track" as const };
    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={fitSpec}
        progressRatio={0.95}
        durationS={20}
        travelDurationS={20}
        climbs={climbs}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    expect(screen.getByTestId("climb-callout-leaders")).toBeInTheDocument();
    expect(screen.getByTestId("climb-leader-climb-1")).toBeInTheDocument();
    expect(screen.getByTestId("climb-leader-climb-2")).toBeInTheDocument();
    const fitPill1 = parsePxRect(screen.getByTestId("climb-callout-climb-1"));
    const fitPill2 = parsePxRect(screen.getByTestId("climb-callout-climb-2"));
    expect(rectsIntersect(fitPill1, fitPill2)).toBe(false);

    const disabledSpec = { ...fitSpec, show_climb_callouts: false };
    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={disabledSpec}
        progressRatio={0.95}
        durationS={20}
        travelDurationS={20}
        climbs={climbs}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    expect(screen.queryByTestId("climb-callout-leaders")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-callout-climb-1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-leader-climb-1")).not.toBeInTheDocument();
  });

  it("registers map.on('move') once across 10 frame updates and re-projects pins on manual move", () => {
    const stage: TimelineStage = {
      ...makeStage(),
      transition: "bed",
    };
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.show_overnight_stops = true;
    spec.visibility_mode = "full";

    const { rerender } = render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.1}
        durationS={20}
        travelDurationS={20}
        renderMode="interactive"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    expect(mockState.moveOnCount).toBe(1);

    for (let i = 2; i <= 10; i++) {
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={i / 10}
          durationS={20}
          travelDurationS={20}
          renderMode="interactive"
          exactSize={{ width: 1280, height: 720 }}
        />,
      );
    }

    expect(mockState.moveOnCount).toBe(1);

    const stopPinBefore = screen.getByTestId("stop-marker-stage-canvas-1");
    const leftBefore = parseFloat(stopPinBefore.style.left);

    act(() => {
      mockState.center = [0.75, 0.25];
      mockState.emit?.("move");
    });

    const stopPinAfter = screen.getByTestId("stop-marker-stage-canvas-1");
    const leftAfter = parseFloat(stopPinAfter.style.left);
    expect(leftAfter).not.toBeCloseTo(leftBefore, 1);
  });

  it("redraws the local export when the browser suspends animation callbacks", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(<TripStageCanvas stages={[makeStage()]} spec={createDefaultRenderSpecV2()}
      progressRatio={0.5} durationS={20} travelDurationS={20} controllerRef={controllerRef}
      renderMode="deterministic" exactSize={{ width: 1280, height: 720 }} />);

    const raf = vi.spyOn(window, "requestAnimationFrame").mockReturnValue(0);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    const before = mockState.redrawCount;
    const signal = new AbortController().signal;
    mockState.areTilesLoaded = false;
    try {
      const frame = controllerRef.current!.redrawForLocalExport(signal, true);
      await vi.waitFor(() => expect(mockState.redrawCount).toBeGreaterThan(before));
      mockState.areTilesLoaded = true;
      await frame;
      const next = mockState.redrawCount;
      await controllerRef.current!.redrawForLocalExport(signal);
      expect(mockState.redrawCount).toBeGreaterThan(next);
      expect(raf).not.toHaveBeenCalled();
    } finally {
      mockState.areTilesLoaded = true;
      raf.mockRestore();
      hidden.mockRestore();
    }
  });

  it("waits for a rendered frame and only waits for idle when tiles are not loaded", async () => {
    const stage = makeStage();
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    const controllerRef = createRef<TripStageCanvasHandle | null>();

    render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.idleOnceCount = 0;
    mockState.loaded = true;
    mockState.areTilesLoaded = true;
    await controllerRef.current!.waitForFrameSettle(true);
    expect(mockState.idleOnceCount).toBe(0);

    mockState.areTilesLoaded = false;
    let settled = false;
    const settlePromise = controllerRef.current!.waitForFrameSettle(true).then(() => {
      settled = true;
    });
    await vi.waitFor(() => {
      expect(mockState.idleOnceCount).toBe(1);
    });
    expect(settled).toBe(false);
    mockState.emit?.("idle");
    await settlePromise;
    expect(settled).toBe(true);
  });

  it("waits for the map at a settlement label mode boundary even with a fixed camera", async () => {
    const first = makeStage();
    const second = {
      ...first,
      id: "city-stage",
      stageOrder: 1,
      points: first.points.map((point) => ({
        ...point,
        globalDistM: point.globalDistM + first.distanceM,
        globalElapsedS: point.globalElapsedS + first.elapsedSeconds,
      })),
    };
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.camera_preset = "flat";
    spec.stage_settlement_label_modes = { [second.id]: "follow_zoom" };
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    const props = { stages: [first, second], spec, durationS: 20, travelDurationS: 20, controllerRef };
    const frame = (progressRatio: number) => (
      <TripStageCanvas {...props} progressRatio={progressRatio} renderMode="deterministic" />
    );
    const { rerender } = render(frame(0.2));
    await controllerRef.current!.waitForFrameSettle(false);

    mockState.loaded = true;
    mockState.areTilesLoaded = true;
    mockState.placementDirty = true;
    rerender(frame(0.8));
    const idleCount = mockState.idleOnceCount;
    let settled = false;
    const pending = controllerRef.current!.waitForFrameSettle(false).then(() => {
      settled = true;
    });
    await vi.waitFor(() => expect(mockState.idleOnceCount).toBe(idleCount + 1));
    expect(settled).toBe(false);
    mockState.placementDirty = false;
    mockState.emit?.("idle");
    await pending;
    expect(settled).toBe(true);

    rerender(frame(0.9));
    await controllerRef.current!.waitForFrameSettle(false);
    expect(mockState.idleOnceCount).toBe(idleCount + 1);
  });

  it("flushes interleaved deck layers and redraw flags strictly before map.redraw during local export without rAF", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const raf = vi.spyOn(window, "requestAnimationFrame").mockReturnValue(0);
    mockState.callOrder = [];
    mockState.needsRedrawCalls = [];
    try {
      await controllerRef.current!.redrawForLocalExport(new AbortController().signal);
      expect(mockState.callOrder).toEqual(["deck.updateLayers", "deck.needsRedraw", "map.redraw"]);
      expect(mockState.needsRedrawCalls).toEqual([{ clearRedrawFlags: true }]);
      expect(raf).not.toHaveBeenCalled();
    } finally {
      raf.mockRestore();
    }
  });

  it("polls redrawForLocalExport while interleaved deck is not initialized even when tiles are loaded", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.loaded = true;
    mockState.areTilesLoaded = true;
    mockState.deckInitialized = false;
    mockState.redrawCount = 0;
    mockState.callOrder = [];
    mockState.needsRedrawCalls = [];

    let completed = false;
    const pending = controllerRef.current!
      .redrawForLocalExport(new AbortController().signal)
      .then(() => {
        completed = true;
      });

    await vi.waitFor(() => expect(mockState.redrawCount).toBeGreaterThanOrEqual(2));
    expect(completed).toBe(false);
    expect(mockState.callOrder).not.toContain("deck.updateLayers");
    expect(mockState.callOrder).not.toContain("deck.needsRedraw");

    mockState.deckInitialized = true;
    await pending;
    expect(completed).toBe(true);
    expect(mockState.needsRedrawCalls).toEqual([{ clearRedrawFlags: true }]);
    expect(mockState.callOrder.slice(-3)).toEqual([
      "deck.updateLayers",
      "deck.needsRedraw",
      "map.redraw",
    ]);
  });

  it("waits in redrawForLocalExport while map placement is dirty or stale even when tiles are loaded", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    for (const flag of ["placementDirty", "placementStale"] as const) {
      mockState.loaded = true;
      mockState.areTilesLoaded = true;
      mockState[flag] = true;
      mockState.redrawCount = 0;

      let settled = false;
      const pending = controllerRef.current!
        .redrawForLocalExport(new AbortController().signal)
        .then(() => {
          settled = true;
        });

      await vi.waitFor(() => expect(mockState.redrawCount).toBeGreaterThanOrEqual(2));
      expect(settled).toBe(false);

      mockState[flag] = false;
      await pending;
      expect(settled).toBe(true);
    }
  });

  it("flushes interleaved deck layers before map.triggerRepaint in waitForFrameSettle", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.callOrder = [];
    mockState.needsRedrawCalls = [];
    await controllerRef.current!.waitForFrameSettle(true);
    expect(mockState.callOrder).toEqual([
      "deck.updateLayers",
      "deck.needsRedraw",
      "map.triggerRepaint",
    ]);
    expect(mockState.needsRedrawCalls).toEqual([{ clearRedrawFlags: true }]);
  });

  it("awaits idle in waitForFrameSettle when placement is dirty or stale even with loaded tiles and fixed camera", async () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.camera_preset = "flat";
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={spec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    for (const flag of ["placementDirty", "placementStale"] as const) {
      mockState.loaded = true;
      mockState.areTilesLoaded = true;
      mockState[flag] = true;
      const idleBefore = mockState.idleOnceCount;

      let settled = false;
      const pending = controllerRef.current!.waitForFrameSettle(false).then(() => {
        settled = true;
      });

      await vi.waitFor(() => expect(mockState.idleOnceCount).toBe(idleBefore + 1));
      expect(settled).toBe(false);

      mockState[flag] = false;
      mockState.emit?.("idle");
      await pending;
      expect(settled).toBe(true);
    }
  });

  it("does not enable 3D terrain for flat topo-relief when terrain_3d is false and enables it only for 3D camera or terrain", () => {
    const flatTopoSpec = createDefaultRenderSpecV2();
    flatTopoSpec.map_style = "topo-relief";
    flatTopoSpec.terrain_3d = false;
    flatTopoSpec.camera_preset = "flat";
    flatTopoSpec.camera_pitch_deg = 0;

    const { rerender } = render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={flatTopoSpec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    act(() => {
      mockState.emit?.("style.load");
    });

    expect(mockState.setTerrainCalls.length).toBeGreaterThan(0);
    expect(mockState.setTerrainCalls.every((call) => call === null)).toBe(true);

    mockState.setTerrainCalls = [];
    const terrain3dSpec = {
      ...flatTopoSpec,
      terrain_3d: true,
    };
    rerender(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={terrain3dSpec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    expect(mockState.setTerrainCalls).toContainEqual(
      expect.objectContaining({
        source: "trip-terrarium-dem",
        exaggeration: expect.any(Number),
      }),
    );

    mockState.setTerrainCalls = [];
    rerender(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={flatTopoSpec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(mockState.setTerrainCalls).toContain(null);

    mockState.setTerrainCalls = [];
    const pitchedTopoSpec = {
      ...flatTopoSpec,
      camera_preset: "dynamic-3d" as const,
      camera_pitch_deg: 45,
    };
    rerender(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={pitchedTopoSpec}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(mockState.setTerrainCalls).toContainEqual(
      expect.objectContaining({
        source: "trip-terrarium-dem",
      }),
    );
  });

  it("marks terrain depth dirty when terrain is active and respects pauseablePlacement.isDone", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.activeTerrain = { source: "trip-terrarium-dem", exaggeration: 1.4 };
    mockState.terrainDepthDirty = false;
    mockState.placementDone = false;
    mockState.redrawCount = 0;

    let done = false;
    const pending = controllerRef.current!
      .redrawForLocalExport(new AbortController().signal)
      .then(() => {
        done = true;
      });

    await vi.waitFor(() => expect(mockState.redrawCount).toBeGreaterThanOrEqual(2));
    expect(done).toBe(false);
    expect(mockState.terrainDepthDirty).toBe(true);

    mockState.placementDone = true;
    await pending;
    expect(done).toBe(true);
  });

  it("aborts redrawForLocalExport immediately while waiting on polling timeout", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.placementDirty = true;
    const abortController = new AbortController();
    const pending = controllerRef.current!.redrawForLocalExport(abortController.signal);
    await vi.waitFor(() => expect(mockState.redrawCount).toBeGreaterThanOrEqual(1));
    abortController.abort(new DOMException("Cancelled", "AbortError"));
    await expect(pending).rejects.toThrow(/Cancelled|Aborted/);
  });

  it("waits for deck initialization and repaints after idle in waitForFrameSettle", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.loaded = true;
    mockState.areTilesLoaded = true;
    mockState.deckInitialized = false;
    mockState.callOrder = [];
    const idleBefore = mockState.idleOnceCount;

    let settled = false;
    const pending = controllerRef.current!.waitForFrameSettle(false).then(() => {
      settled = true;
    });

    await vi.waitFor(() => expect(mockState.idleOnceCount).toBe(idleBefore + 1));
    expect(settled).toBe(false);

    mockState.deckInitialized = true;
    mockState.emit?.("idle");
    await pending;
    expect(settled).toBe(true);
    expect(mockState.callOrder.slice(-3)).toEqual([
      "deck.updateLayers",
      "deck.needsRedraw",
      "map.triggerRepaint",
    ]);
  });

  it("does not stall for a second idle when MapLibre fires idle synchronously during render", async () => {
    const controllerRef = createRef<TripStageCanvasHandle | null>();
    render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={createDefaultRenderSpecV2()}
        progressRatio={0.5}
        durationS={20}
        travelDurationS={20}
        controllerRef={controllerRef}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    mockState.loaded = true;
    mockState.areTilesLoaded = false;
    mockState.emitIdleOnRender = true;
    const idleBefore = mockState.idleOnceCount;

    await controllerRef.current!.waitForFrameSettle(true);
    expect(mockState.idleOnceCount).toBe(idleBefore);
  });

  it("smoothly blends street-level zoom and pan across stage boundaries in both follow-marker and fit-track modes without bearing jumps", () => {
    const stage1: TimelineStage = {
      id: "stage-focus-1",
      name: "Approach Stage",
      dayIndex: 1,
      stageOrder: 0,
      activityType: "cycling",
      color: "#38bdf8",
      transition: "none",
      distanceM: 10_000,
      elevationGainM: 150,
      movingSeconds: 1800,
      elapsedSeconds: 1800,
      hasTimestamps: true,
      points: [
        makePoint(0.45, 0.22, 0, 0, 2),
        makePoint(0.55, 0.25, 10_000, 1800, 3),
      ],
    };
    const stage2: TimelineStage = {
      id: "stage-focus-2",
      name: "City Walk Stage",
      dayIndex: 1,
      stageOrder: 1,
      activityType: "walking",
      color: "#14b8a6",
      transition: "none",
      distanceM: 10_000,
      elevationGainM: 40,
      movingSeconds: 1800,
      elapsedSeconds: 1800,
      hasTimestamps: true,
      points: [
        { ...makePoint(0.55, 0.25, 0, 0, 1), globalDistM: 10_000, globalElapsedS: 1800 },
        { ...makePoint(0.60, 0.26, 10_000, 1800, 1), globalDistM: 20_000, globalElapsedS: 3600 },
      ],
    };
    const stage3: TimelineStage = {
      id: "stage-focus-3",
      name: "Return Stage",
      dayIndex: 2,
      stageOrder: 2,
      activityType: "cycling",
      color: "#f59e0b",
      transition: "none",
      distanceM: 10_000,
      elevationGainM: 120,
      movingSeconds: 1800,
      elapsedSeconds: 1800,
      hasTimestamps: true,
      points: [
        { ...makePoint(0.60, 0.26, 0, 0, 2), globalDistM: 20_000, globalElapsedS: 3600 },
        { ...makePoint(0.70, 0.29, 10_000, 1800, 2), globalDistM: 30_000, globalElapsedS: 5400 },
      ],
    };
    const multiStages = [stage1, stage2, stage3];

    const followSpec = createDefaultRenderSpecV2();
    followSpec.camera_mode = "follow-marker";
    followSpec.camera_preset = "flat";
    followSpec.stage_camera_overrides = {
      "stage-focus-2": {
        focus_mode: "street",
        target_zoom: 15.8,
        speed_multiplier: 0.45,
        transition_margin: 0.02,
      },
    };

    const { rerender } = render(
      <TripStageCanvas
        stages={multiStages}
        spec={followSpec}
        progressRatio={0.15}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );

    const frame = screen.getByTestId("deterministic-map-frame");
    const zoomInStage1 = Number(frame.getAttribute("data-follow-zoom"));
    expect(zoomInStage1).toBeLessThan(14.5);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={followSpec}
        progressRatio={1 / 3}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const zoomAtBoundary = Number(frame.getAttribute("data-follow-zoom"));
    expect(zoomAtBoundary).toBeGreaterThan(zoomInStage1);
    expect(zoomAtBoundary).toBeLessThan(15.8);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={followSpec}
        progressRatio={0.5}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const zoomInStage2 = Number(frame.getAttribute("data-follow-zoom"));
    expect(zoomInStage2).toBeCloseTo(15.8, 3);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={followSpec}
        progressRatio={0.85}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const zoomInStage3 = Number(frame.getAttribute("data-follow-zoom"));
    expect(zoomInStage3).toBeLessThan(14.5);

    for (const call of mockState.jumpToCalls) {
      if (call.bearing !== undefined) {
        expect(call.bearing).toBe(0);
      }
    }

    mockState.jumpToCalls = [];
    const fitSpec = { ...followSpec, camera_mode: "fit-track" as const };

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={fitSpec}
        progressRatio={0.15}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(frame.getAttribute("data-follow-zoom")).toBeNull();
    expect(mockState.zoom).toBeCloseTo(10.5, 3);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={fitSpec}
        progressRatio={1 / 3}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const fitMidZoom = Number(frame.getAttribute("data-follow-zoom"));
    expect(fitMidZoom).toBeCloseTo((10.5 + 15.8) / 2, 2);
    expect(mockState.zoom).toBeCloseTo(fitMidZoom, 2);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={fitSpec}
        progressRatio={0.5}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(Number(frame.getAttribute("data-follow-zoom"))).toBeCloseTo(15.8, 3);
    expect(mockState.zoom).toBeCloseTo(15.8, 3);

    rerender(
      <TripStageCanvas
        stages={multiStages}
        spec={fitSpec}
        progressRatio={0.85}
        durationS={30}
        travelDurationS={30}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(frame.getAttribute("data-follow-zoom")).toBeNull();
    expect(mockState.zoom).toBeCloseTo(10.5, 3);
    for (const call of mockState.jumpToCalls) {
      if (call.bearing !== undefined) {
        expect(call.bearing).toBe(0);
      }
    }
  });

  it("shows mountain icon, summit name and elevation in the callout without the category, sized by the shared estimate", () => {
    const stage = makeStage();
    const name = "Passo di Giau e Falzarego";
    const climbs = makeClimbs().slice(0, 1).map((c) => ({ ...c, summit_name: name }));
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.show_climb_callouts = true;
    render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.95}
        durationS={20}
        travelDurationS={20}
        climbs={climbs}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const callout = screen.getByTestId("climb-callout-climb-1");
    expect(callout).toHaveTextContent(name);
    expect(callout).toHaveTextContent("1560 m");
    expect(callout).not.toHaveTextContent("Cat 1");
    expect(callout).not.toHaveTextContent("Fictional Col Alpha");
    expect(callout.querySelector("svg")).not.toBeNull();
    const width = parseFloat(callout.style.width);
    expect(width).toBe(estimateClimbCalloutWidth(name, "1560 m"));
    expect(width).toBeGreaterThan(136);
    expect(width).toBeLessThanOrEqual(200);
  });

  function namedClimb(
    id: string,
    summitName: string | null,
    category: ClimbHighlightOut["category"],
    summitProgress: number,
    lon: number,
    lat: number,
  ): ClimbHighlightOut {
    return {
      ...makeClimbs()[0]!,
      id,
      name: `Generated ${id}`,
      summit_name: summitName,
      category,
      start_progress: summitProgress - 0.03,
      end_progress: summitProgress,
      summit_progress: summitProgress,
      summit_lon: lon,
      summit_lat: lat,
    };
  }

  function renderClimbFrame(
    climbs: ClimbHighlightOut[],
    progressRatio: number,
    overrides: Partial<ReturnType<typeof createDefaultRenderSpecV2>> = {},
    exact: { width: number; height: number } | null = { width: 1280, height: 720 },
  ) {
    const spec = { ...createDefaultRenderSpecV2(), show_climb_callouts: true, ...overrides };
    return render(
      <TripStageCanvas
        stages={[makeStage()]}
        spec={spec}
        progressRatio={progressRatio}
        durationS={20}
        travelDurationS={20}
        climbs={climbs}
        {...(exact ? { renderMode: "deterministic" as const, exactSize: exact } : {})}
      />,
    );
  }

  function labelRect(label: HTMLElement): Rect {
    const width = (label.textContent ?? "").length * DOM_PIN_LABEL_METRICS.charPx;
    return {
      x: parseFloat(label.style.left) - width / 2,
      y: parseFloat(label.style.top),
      width,
      height: DOM_PIN_LABEL_METRICS.height,
    };
  }

  function labelledIds(): string[] {
    return screen
      .queryAllByTestId(/^climb-pin-label-(?!layer$)/)
      .map((el) => el.getAttribute("data-testid")!.replace("climb-pin-label-", ""))
      .sort();
  }

  it("draws no callout, leader or pin label for an unnamed climb", () => {
    const [named, other] = makeClimbs();
    renderClimbFrame([named!, { ...other!, summit_name: null }], 0.95, { camera_mode: "follow-marker" });
    expect(screen.queryByTestId("climb-callout-climb-2")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-leader-climb-2")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-pin-label-climb-2")).not.toBeInTheDocument();
  });

  it("shows the pin label again in the same camera mode once summit plus callout duration has passed", () => {
    const climbs = [namedClimb("A", "Fictional Alpha", "Cat 1", 0.3, 0.51, 0.238)];
    const spec = { camera_mode: "follow-marker" as const, climb_callout_duration_s: 0.3 };
    const during = renderClimbFrame(climbs, 0.3 + 0.1 / 20, spec);
    expect(screen.getByTestId("climb-callout-A")).toBeInTheDocument();
    expect(screen.queryByTestId("climb-pin-label-A")).not.toBeInTheDocument();
    during.unmount();
    renderClimbFrame(climbs, 0.4, spec);
    expect(screen.queryByTestId("climb-callout-A")).not.toBeInTheDocument();
    expect(screen.getByTestId("climb-pin-label-A")).toHaveTextContent("Fictional Alpha");
  });

  it("fades the pin label with the callout: hidden while fading in and holding, 1 - callout opacity while fading out, full after", () => {
    const climbs = [namedClimb("A", "Fictional Alpha", "Cat 1", 0.3, 0.51, 0.238)];
    const spec = { camera_mode: "fit-track" as const, climb_callout_duration_s: 4 };
    for (const progress of [0.305, 0.4]) {
      const frame = renderClimbFrame(climbs, progress, spec);
      expect(screen.getByTestId("climb-callout-A")).toBeInTheDocument();
      expect(screen.queryByTestId("climb-pin-label-A")).not.toBeInTheDocument();
      frame.unmount();
    }

    const fading = renderClimbFrame(climbs, 0.515, spec);
    const calloutOpacity = parseFloat(screen.getByTestId("climb-callout-A").style.opacity);
    expect(calloutOpacity).toBeGreaterThan(0.05);
    expect(calloutOpacity).toBeLessThan(0.95);
    expect(parseFloat(screen.getByTestId("climb-pin-label-A").style.opacity)).toBeCloseTo(1 - calloutOpacity, 2);
    fading.unmount();

    renderClimbFrame(climbs, 0.53, spec);
    expect(screen.queryByTestId("climb-callout-A")).not.toBeInTheDocument();
    expect(parseFloat(screen.getByTestId("climb-pin-label-A").style.opacity)).toBe(1);
  });

  it("never draws a pin label on top of another climb's visible callout", () => {
    for (const mode of ["follow-marker", "fit-track"] as const) {
      for (const [dLon, dLat] of [[0.004, 0.0012], [0.008, 0.0024], [0.012, 0.0036], [0.02, 0.006]] as const) {
        const climbs = [
          namedClimb("A", "Passo Fictional Uno", "Cat 2", 0.3, 0.51, 0.238),
          namedClimb("B", "Passo Fictional Due", "Cat 3", 0.32, 0.51 + dLon, 0.238 + dLat),
        ];
        const frame = renderClimbFrame(climbs, 0.325, { camera_mode: mode, climb_callout_duration_s: 0.3 });
        const callout = screen.queryByTestId("climb-callout-B");
        const label = screen.queryByTestId("climb-pin-label-A");
        expect(screen.queryByTestId("climb-callout-A")).not.toBeInTheDocument();
        if (callout && label) {
          expect(rectsIntersect(labelRect(label), parsePxRect(callout))).toBe(false);
        }
        frame.unmount();
      }
    }
  });

  it("drops the pin label of an earlier climb whose box lands under the later climb's callout and keeps its dot", () => {
    const climbs = [
      namedClimb("A", "Passo Fictional Uno", "Cat 2", 0.3, 0.51, 0.238),
      namedClimb("B", "Passo Fictional Due", "Cat 3", 0.32, 0.514, 0.2392),
    ];
    renderClimbFrame(climbs, 0.325, { camera_mode: "fit-track", climb_callout_duration_s: 0.3 });
    expect(screen.getByTestId("climb-callout-B")).toBeInTheDocument();
    expect(screen.queryByTestId("climb-pin-label-A")).not.toBeInTheDocument();
  });

  it("keeps pin labels clear of the statistics panel, elevation chart and colour legend", () => {
    let labelled = 0;
    for (let lonStep = 0; lonStep < 9; lonStep++) {
      for (let latStep = 0; latStep < 9; latStep++) {
        const climbs = [
          namedClimb("A", "Passo Fictional", "Cat 2", 0.3, 0.25 + lonStep * 0.075, 0.08 + latStep * 0.04),
        ];
        const frame = renderClimbFrame(climbs, 0.95, {
          camera_mode: "fit-track",
          climb_callout_duration_s: 0.3,
          statistics_panels: [{ ...createDefaultStatisticsPanelConfig(), elevation_chart: true }],
          color_by: "grade",
        });
        const label = screen.queryByTestId("climb-pin-label-A");
        const solved = solveStageLayout(
          mockState.solveInputs.at(-1) as Parameters<typeof solveStageLayout>[0],
        );
        const obstacles = [
          ...solved.huds.map((hud) => hud?.rect),
          solved.colorLegend?.rect,
        ].filter((rect): rect is Rect => Boolean(rect));
        expect(obstacles.length).toBeGreaterThan(1);
        if (label) {
          labelled += 1;
          for (const rect of obstacles) {
            expect(rectsIntersect(labelRect(label), rect)).toBe(false);
          }
        }
        frame.unmount();
      }
    }
    expect(labelled).toBeGreaterThan(10);
    expect(labelled).toBeLessThan(81);
  });

  it("labels the same climbs in the half-scale preview as in the export frame", () => {
    const resolution = "1920x1080" as const;
    let differing = 0;
    for (const dLon of [0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.1]) {
      const climbs = [
        namedClimb("A", "Passo Uno", "Cat 2", 0.3, 0.51, 0.238),
        namedClimb("B", "Passo Due", "Cat 3", 0.32, 0.51 + dLon, 0.238),
      ];
      const spec = { camera_mode: "fit-track" as const, resolution, climb_callout_duration_s: 0.3 };
      const exact = renderClimbFrame(climbs, 0.95, spec, { width: 1920, height: 1080 });
      const exportIds = labelledIds();
      exact.unmount();
      mockState.cameraForBoundsZoom = 9.5;
      const preview = renderClimbFrame(climbs, 0.95, spec, null);
      const previewIds = labelledIds();
      preview.unmount();
      mockState.cameraForBoundsZoom = 10.5;
      expect(previewIds).toEqual(exportIds);
      if (exportIds.length === 1) differing += 1;
    }
    expect(differing).toBeGreaterThan(0);
  });

  it("scales the pin label with the frame like the callouts do in the preview", () => {
    const climbs = [namedClimb("A", "Passo Uno", "Cat 2", 0.3, 0.51, 0.238)];
    renderClimbFrame(climbs, 0.95, { camera_mode: "fit-track", resolution: "1920x1080" }, null);
    const layer = screen.getByTestId("climb-pin-label-layer");
    expect(layer.style.transform).toBe("scale(0.5)");
    expect(layer).toContainElement(screen.getByTestId("climb-pin-label-A"));
  });

  it("fades climb callouts and leader lines in, holds, and removes them after climb_callout_duration_s, while keeping them permanently when duration is 0", () => {
    const stage = makeStage();
    const earlyClimb: ClimbHighlightOut = {
      id: "climb-early",
      stage_id: "stage-canvas-1",
      name: "Fictional Early Ridge",
      summit_name: "Early Ridge",
      category: "Cat 2",
      start_dist_m: 4000,
      end_dist_m: 6000,
      start_progress: 0.2,
      end_progress: 0.3,
      summit_progress: 0.3,
      summit_lat: 0.238,
      summit_lon: 0.51,
      summit_elev_m: 1440,
      distance_m: 2000,
      elevation_gain_m: 160,
      avg_grade_pct: 6.5,
      max_grade_pct: 9.0,
      fiets_score: 4.5,
    };

    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.duration_seconds = 20;
    spec.intro_hold_seconds = 0;
    spec.outro_hold_seconds = 0;
    spec.show_climb_callouts = true;
    spec.climb_callout_duration_s = 4.0;

    const { rerender } = render(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.3025}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const fadeInCallout = screen.getByTestId("climb-callout-climb-early");
    const fadeInLeaderGroup = screen.getByTestId("climb-leader-group-climb-early");
    const fadeInOpacity = parseFloat(fadeInCallout.style.opacity);
    expect(fadeInOpacity).toBeGreaterThan(0.25);
    expect(fadeInOpacity).toBeLessThan(1.0);
    expect(parseFloat(fadeInLeaderGroup.style.opacity)).toBeCloseTo(fadeInOpacity, 2);

    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.4}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(parseFloat(screen.getByTestId("climb-callout-climb-early").style.opacity)).toBeCloseTo(1, 2);

    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.49}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const fadeOutOpacity = parseFloat(screen.getByTestId("climb-callout-climb-early").style.opacity);
    expect(fadeOutOpacity).toBeGreaterThan(0.01);
    expect(fadeOutOpacity).toBeLessThan(0.8);
    expect(
      parseFloat(screen.getByTestId("climb-leader-group-climb-early").style.opacity),
    ).toBeCloseTo(fadeOutOpacity, 2);

    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={spec}
        progressRatio={0.55}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(screen.queryByTestId("climb-callout-climb-early")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-leader-climb-early")).not.toBeInTheDocument();
    expect(screen.queryByTestId("climb-callout-leaders")).not.toBeInTheDocument();

    const alwaysSpec = { ...spec, climb_callout_duration_s: 0 };
    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={alwaysSpec}
        progressRatio={0.55}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    expect(screen.getByTestId("climb-callout-climb-early")).toBeInTheDocument();
    expect(screen.getByTestId("climb-anchor-climb-early")).toBeInTheDocument();

    const scaledSpec = { ...alwaysSpec, climb_callout_scale: 1.75 };
    rerender(
      <TripStageCanvas
        stages={[stage]}
        spec={scaledSpec}
        progressRatio={0.55}
        durationS={20}
        travelDurationS={20}
        climbs={[earlyClimb]}
        renderMode="deterministic"
        exactSize={{ width: 1280, height: 720 }}
      />,
    );
    const scaledCallout = screen.getByTestId("climb-callout-climb-early");
    expect(scaledCallout.getAttribute("data-callout-scale")).toBe("1.75");
    expect(parseFloat(scaledCallout.style.height)).toBe(Math.round(32 * 1.75));
    const anchorDot = screen.getByTestId("climb-anchor-climb-early");
    const leaderLine = screen.getByTestId("climb-leader-climb-early");
    const leaderSvg = screen.getByTestId("climb-callout-leaders");
    expect(leaderSvg.getAttribute("viewBox")).toBe("0 0 1280 720");
    expect(anchorDot.getAttribute("cx")).toBe(leaderLine.getAttribute("x1"));
    expect(anchorDot.getAttribute("cy")).toBe(leaderLine.getAttribute("y1"));
    const x2 = Number(leaderLine.getAttribute("x2"));
    const y2 = Number(leaderLine.getAttribute("y2"));
    const pillLeft = parseFloat(scaledCallout.style.left);
    const pillTop = parseFloat(scaledCallout.style.top);
    const pillW = parseFloat(scaledCallout.style.width);
    const pillH = parseFloat(scaledCallout.style.height);
    expect(x2).toBeGreaterThanOrEqual(pillLeft);
    expect(x2).toBeLessThanOrEqual(pillLeft + pillW);
    expect(y2).toBeGreaterThanOrEqual(pillTop);
    expect(y2).toBeLessThanOrEqual(pillTop + pillH);
    expect(
      x2 === pillLeft || x2 === pillLeft + pillW || y2 === pillTop || y2 === pillTop + pillH,
    ).toBe(true);
    expect(screen.getByTestId("climb-leader-climb-early")).toBeInTheDocument();
    expect(parseFloat(screen.getByTestId("climb-callout-climb-early").style.opacity)).toBeCloseTo(1, 2);
  });
  describe("editor preview matches the export", () => {
    const FRAMES = ["1920x1080", "1080x1920", "1080x1080", "720x1280"] as const;
    const EIGHT_METRICS = [
      "trip-day",
      "distance-travelled",
      "distance-remaining",
      "speed",
      "elevation",
      "elapsed-time",
      "grade",
      "hr",
    ] as const;

    function frameSpec(resolution: (typeof FRAMES)[number], count: number) {
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "fit-track";
      spec.resolution = resolution;
      spec.statistics_panels = [
        {
          ...createDefaultStatisticsPanelConfig(),
          position: "bottom",
          metrics: EIGHT_METRICS.slice(0, count) as unknown as typeof spec.statistics_panels[0]["metrics"],
        },
      ];
      return spec;
    }

    function renderFrame(spec: ReturnType<typeof frameSpec>, mode: "interactive" | "deterministic", progressRatio = 0.5) {
      const [w, h] = spec.resolution.split("x").map(Number) as [number, number];
      return render(
        <TripStageCanvas
          stages={[makeStage()]}
          spec={spec}
          progressRatio={progressRatio}
          durationS={20}
          travelDurationS={20}
          renderMode={mode}
          exactSize={mode === "deterministic" ? { width: w, height: h } : undefined}
        />,
      );
    }

    function scaleOf(el: HTMLElement): number {
      const match = /scale\(([^)]+)\)/.exec(el.style.transform);
      return match ? parseFloat(match[1]!) : 1;
    }

    function ancestorScale(el: HTMLElement): number {
      let product = 1;
      for (let node = el.parentElement; node; node = node.parentElement) {
        product *= scaleOf(node);
      }
      return product;
    }

    function valueFontPercentOfWidth(frameWidth: number): number {
      const hud = screen.getByTestId("statistics-hud");
      const value = hud.querySelector("[data-metric] span:last-child") as HTMLElement;
      const effective = parseFloat(value.style.fontSize) * scaleOf(hud) * ancestorScale(hud);
      return (effective / frameWidth) * 100;
    }

    function layerOf(testId: string): HTMLElement {
      const layer = screen.getByTestId(testId).closest<HTMLElement>('[data-testid="stage-overlay-layer"]');
      expect(layer, `${testId} inside the overlay layer`).not.toBeNull();
      return layer!;
    }

    function expectScaledToFrame(testId: string, scale = 960 / 1080) {
      expect(ancestorScale(screen.getByTestId(testId)), testId).toBeCloseTo(scale, 4);
    }

    it("lays the preview HUD out at the export resolution and scales the overlay layer", () => {
      const spec = frameSpec("1080x1920", 5);
      const exported = renderFrame(spec, "deterministic");
      const exportHud = screen.getByTestId("statistics-hud");
      const expected = {
        left: exportHud.style.left,
        top: exportHud.style.top,
        transform: exportHud.style.transform,
      };
      exported.unmount();

      renderFrame(spec, "interactive");
      const layer = layerOf("statistics-hud");
      expect(layer.style.width).toBe("1080px");
      expect(layer.style.height).toBe("1920px");
      expect(scaleOf(layer)).toBeCloseTo(960 / 1080, 4);
      const hud = screen.getByTestId("statistics-hud");
      expect({ left: hud.style.left, top: hud.style.top, transform: hud.style.transform }).toEqual(expected);
    });


    function lastSolveInput() {
      return mockState.solveInputs[mockState.solveInputs.length - 1] as Parameters<typeof solveStageLayout>[0];
    }

    function expectPaddingClose(
      actual: { top: number; bottom: number; left: number; right: number } | undefined,
      expected: { top: number; bottom: number; left: number; right: number },
    ) {
      expect(actual).toBeDefined();
      for (const side of ["top", "bottom", "left", "right"] as const) {
        expect(actual![side]).toBeCloseTo(expected[side], 0);
      }
    }

    function renderPortrait(
      patch: (spec: ReturnType<typeof frameSpec>) => void,
      progressRatio: number,
      props: {
        climbs?: ClimbHighlightOut[];
        matchedPhotos?: MatchedPhoto[];
        activePhoto?: ActivePhotoDisplay;
      } = {},
    ) {
      const spec = frameSpec("1080x1920", 5);
      patch(spec);
      return {
        spec,
        ...render(
          <TripStageCanvas
            stages={[makeStage()]}
            spec={spec}
            progressRatio={progressRatio}
            durationS={20}
            travelDurationS={20}
            climbs={props.climbs}
            matchedPhotos={props.matchedPhotos}
            activePhoto={props.activePhoto}
            renderMode="interactive"
          />,
        ),
      };
    }

    it("draws the panel, elevation chart, legend, watermark and climb callouts inside scaled layers", () => {
      renderPortrait(
        (spec) => {
          spec.is_preview = true;
          spec.statistics_panels[0]!.elevation_chart = true;
          spec.color_by = "grade";
          spec.show_climb_callouts = true;
        },
        0.95,
        { climbs: makeClimbs() },
      );
      for (const id of [
        "statistics-hud",
        "color-by-legend",
        "preview-watermark",
        "climb-callout-climb-1",
        "climb-callout-leaders",
      ]) {
        expectScaledToFrame(id);
      }
    });

    it("draws the elevation chart box at its own size inside the panel", () => {
      const spec = frameSpec("1920x1080", 5);
      spec.statistics_panels[0]!.elevation_chart = true;
      spec.statistics_panels[0]!.elevation_chart_scale = 1.5;
      renderFrame(spec, "deterministic");
      const chart = screen.getByTestId("hud-elevation-chart");
      expect(chart.style.width).toBe("354px");
      expect(chart.style.height).toBe("126px");
      expect(scaleOf(chart.firstElementChild as HTMLElement)).toBe(1.5);
    });

    it("draws the panel with the chart at the solved rect", () => {
      const spec = frameSpec("1080x1920", 5);
      spec.statistics_panels[0]!.elevation_chart = true;
      renderFrame(spec, "deterministic");
      const hud = screen.getByTestId("statistics-hud");
      const placed = solveStageLayout(
        mockState.solveInputs.at(-1) as Parameters<typeof solveStageLayout>[0],
      ).huds[0]!;
      expect(placed.slot).toBe("bottom-center");
      expect(hud.style.left).toBe(`${placed.rect.x + placed.rect.width / 2}px`);
      expect(hud.style.top).toBe(`${placed.rect.y}px`);
      expect(scaleOf(hud)).toBe(placed.scale);
      expect(parseFloat(hud.style.width) * placed.scale).toBeCloseTo(placed.rect.width, 2);
      expect(parseFloat(hud.style.height) * placed.scale).toBeCloseTo(placed.rect.height, 2);
    });

    it("draws no floating elevation chart outside a panel", () => {
      const spec = frameSpec("1920x1080", 5);
      renderFrame(spec, "deterministic");
      expect(screen.queryByTestId("hud-elevation-chart")).not.toBeInTheDocument();
      expect(screen.queryByTestId("canvas-elevation-overlay")).not.toBeInTheDocument();
    });

    it("draws the chapter card at landscape scale 1.0 without a transform", () => {
      const spec = frameSpec("1920x1080", 5);
      spec.show_chapter_cards = true;
      renderFrame(spec, "deterministic", 0.01);
      const card = screen.getByTestId("chapter-card");
      expect(card.style.transform).toBe("");
      expect(card.style.transformOrigin).toBe("");
    });

    it("draws the chapter card at the solved size and scale", () => {
      const spec = frameSpec("1080x1920", 5);
      spec.show_chapter_cards = true;
      spec.chapter_card_scale = 1.2;
      renderFrame(spec, "deterministic", 0.01);
      const card = screen.getByTestId("chapter-card");
      expect(scaleOf(card)).toBeCloseTo(1.2 * 1.6, 2);
      expect(parseFloat(card.style.width) * scaleOf(card)).toBeCloseTo(
        Math.round(estimateChapterCardSize(1080).width * 1.92),
        2,
      );
    });

    it("draws the chapter card and the finale poster inside the scaled layer", () => {
      const chapter = renderPortrait((spec) => {
        spec.show_chapter_cards = true;
      }, 0.01);
      expectScaledToFrame("chapter-card");
      chapter.unmount();
      renderPortrait((spec) => {
        spec.show_finale_poster = true;
      }, 1);
      expectScaledToFrame("finale-poster-card");
    });

    it("scales the fit-track map padding by the overlay scale", () => {
      renderPortrait(() => {}, 0.5);
      const input = lastSolveInput();
      const framePadding = solveStageLayout(input).fitPadding;
      const scale = 960 / 1080;
      const passed = mockState.cameraForBoundsCalls[mockState.cameraForBoundsCalls.length - 1]?.padding;
      expect(framePadding.bottom).toBeGreaterThan(100);
      expectPaddingClose(passed, scaleViewportPadding(framePadding, scale));
    });

    it("scales the follow-marker map padding and zooms the layout camera by the overlay scale", () => {
      renderPortrait((spec) => {
        spec.camera_mode = "follow-marker";
      }, 0.5);
      const input = lastSolveInput();
      const scale = 960 / 1080;
      const followJump = [...mockState.jumpToCalls].reverse().find((call) => call.padding && call.padding.bottom > 0);
      expect(followJump).toBeDefined();
      expectPaddingClose(followJump!.padding, scaleViewportPadding(solveStageLayout(input).followPadding, scale));

      const camera = input.followCamera!;
      expect(camera.zoom).toBeCloseTo(followJump!.zoom! - Math.log2(scale), 6);
      const target: [number, number] = [camera.center[0] + 0.01, camera.center[1] + 0.006];
      const inFrame = projectLngLatToScreen(target, camera.center, camera.zoom, 45, camera.bearing, 1080, 1920);
      const inPreview = projectLngLatToScreen(target, camera.center, followJump!.zoom!, 45, camera.bearing, 960, 1707);
      expect(inFrame.x).toBeCloseTo(inPreview.x / scale, 0);
      expect(inFrame.y).toBeCloseTo(inPreview.y / scale, -1);
    });

    it("anchors climb leader lines at the summit in frame pixels", () => {
      renderPortrait(
        (spec) => {
          spec.show_climb_callouts = true;
        },
        0.95,
        { climbs: makeClimbs() },
      );
      const scale = 960 / 1080;
      const leader = screen.getByTestId("climb-leader-climb-1");
      const summit = projectLngLatToScreen([0.632, 0.274], [0.55, 0.25], 10.5, 0, 0, 960, 1707);
      expect(summit.visible).toBe(true);
      expect(parseFloat(leader.getAttribute("x1")!) * scale).toBeCloseTo(summit.x, 0);
      expect(parseFloat(leader.getAttribute("y1")!) * scale).toBeCloseTo(summit.y, 0);
    });

    it("keeps the climb callout layer in the markers stacking order like the export", () => {
      renderPortrait(
        (spec) => {
          spec.show_climb_callouts = true;
        },
        0.95,
        { climbs: makeClimbs() },
      );
      expect(screen.getByTestId("climb-overlay-layer").className).not.toMatch(/(^|\s)z-/);
    });

    it("draws the preview watermark at the solved box, above a panel that covers its default corner", () => {
      const spec = frameSpec("1080x1920", 5);
      spec.is_preview = true;
      const exported = renderFrame(spec, "deterministic");
      const expected = (() => {
        const el = screen.getByTestId("preview-watermark");
        return { left: el.style.left, top: el.style.top, width: el.style.width, height: el.style.height };
      })();
      const exportHudTop = parseFloat(screen.getByTestId("statistics-hud").style.top);
      exported.unmount();

      renderFrame(spec, "interactive");
      const watermark = screen.getByTestId("preview-watermark");
      expect({ left: watermark.style.left, top: watermark.style.top, width: watermark.style.width, height: watermark.style.height }).toEqual(expected);
      expect(parseFloat(watermark.style.top) + parseFloat(watermark.style.height) + 12).toBe(exportHudTop);
    });

    it("lays the editor out like the export when the resolution chip is shown", () => {
      const configure = (spec: ReturnType<typeof frameSpec>) => {
        spec.show_chapter_cards = true;
        spec.statistics_panels[0]!.position = "bottom";
      };
      const spec = frameSpec("1080x1920", 5);
      configure(spec);
      const exported = renderFrame(spec, "deterministic", 0.01);
      const card = screen.getByTestId("chapter-card");
      const expected = { left: card.style.left, top: card.style.top };
      exported.unmount();

      vi.stubGlobal(
        "ResizeObserver",
        class {
          constructor(private readonly callback: () => void) {}
          observe() {
            this.callback();
          }
          disconnect() {}
          unobserve() {}
        },
      );
      const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(303);
      const height = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(540);
      try {
        renderPortrait(configure, 0.01);
        expect(scaleOf(layerOf("chapter-card"))).toBeLessThan(0.35);
        const editorCard = screen.getByTestId("chapter-card");
        expect({ left: editorCard.style.left, top: editorCard.style.top }).toEqual(expected);
        expect(screen.getByTestId("editor-resolution-chip")).toBeInTheDocument();
      } finally {
        width.mockRestore();
        height.mockRestore();
        vi.unstubAllGlobals();
      }
    });

    it("draws the photo card and its polaroid leader inside the scaled layer at the pin", () => {
      const photo: MatchedPhoto = {
        id: "photo-1",
        caption: null,
        width: 400,
        height: 300,
        takenAtUtc: null,
        takenAtMs: null,
        lat: 0.274,
        lon: 0.632,
        matchedPosition: [0.632, 0.274],
        pinPosition: [0.632, 0.274],
        matchedProgress: 0.1,
        matchMethod: "gps",
        src: "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
      };
      renderPortrait(
        (spec) => {
          spec.show_photos = true;
          spec.photo_card_style = "polaroid";
        },
        0.5,
        {
          matchedPhotos: [photo],
          activePhoto: { photo, opacity: 1, scale: 1, kenBurnsScale: 1, elapsedInDisplayS: 1, displayDurationS: 3 },
        },
      );
      const scale = 960 / 1080;
      expectScaledToFrame("photo-stop-card");
      expectScaledToFrame("photo-leader");
      const leader = screen.getByTestId("photo-leader");
      const pin = projectLngLatToScreen([0.632, 0.274], [0.55, 0.25], 10.5, 0, 0, 960, 1707);
      expect(pin.visible).toBe(true);
      expect(parseFloat(leader.getAttribute("x1")!) * scale).toBeCloseTo(pin.x, 0);
      expect(parseFloat(leader.getAttribute("y1")!) * scale).toBeCloseTo(pin.y, 0);
    });

    for (const resolution of FRAMES) {
      for (const count of [5, 8]) {
        it(`keeps the panel value font within 5 percent of the export for ${resolution} with ${count} metrics`, () => {
          const [w] = resolution.split("x").map(Number) as [number, number];
          const spec = frameSpec(resolution, count);
          const exported = renderFrame(spec, "deterministic");
          const exportPct = valueFontPercentOfWidth(w);
          exported.unmount();
          renderFrame(spec, "interactive");
          const previewPct = valueFontPercentOfWidth(960);
          expect(Math.abs(previewPct - exportPct) / exportPct).toBeLessThan(0.05);
        });
      }
    }
  });

  describe("optical camera zoom, overlay isolation, and pixelRatio guard", () => {
    function makeVariableSpeedStage(): TimelineStage {
      const startLat = 46.0;
      const startLon = 8.0;
      const metersPerDegLon = 111_320 * Math.cos((startLat * Math.PI) / 180);
      const points: TimelinePoint[] = [];
      let lon = startLon;
      let dist = 0;
      let elapsed = 0;
      points.push({
        lat: startLat,
        lon,
        lonUnwrapped: lon,
        elevM: 800,
        cumDistM: 0,
        globalDistM: 0,
        speedMps: 1.5,
        gradePct: 4,
        elapsedS: 0,
        globalElapsedS: 0,
        tsUtcMs: 1_750_000_000_000,
        segmentIdx: 0,
      });
      for (let i = 0; i < 40; i++) {
        const stepDist = 1500 / 40;
        const stepDur = 1000 / 40;
        lon += stepDist / metersPerDegLon;
        dist += stepDist;
        elapsed += stepDur;
        points.push({
          lat: startLat,
          lon,
          lonUnwrapped: lon,
          elevM: 800 + i * 5,
          cumDistM: dist,
          globalDistM: dist,
          speedMps: stepDist / stepDur,
          gradePct: 6,
          elapsedS: elapsed,
          globalElapsedS: elapsed,
          tsUtcMs: 1_750_000_000_000 + elapsed * 1000,
          segmentIdx: 0,
        });
      }
      for (let i = 0; i < 40; i++) {
        const stepDist = 30_000 / 40;
        const stepDur = 1000 / 40;
        lon += stepDist / metersPerDegLon;
        dist += stepDist;
        elapsed += stepDur;
        points.push({
          lat: startLat,
          lon,
          lonUnwrapped: lon,
          elevM: 1000 - i * 4,
          cumDistM: dist,
          globalDistM: dist,
          speedMps: stepDist / stepDur,
          gradePct: -3,
          elapsedS: elapsed,
          globalElapsedS: elapsed,
          tsUtcMs: 1_750_000_000_000 + elapsed * 1000,
          segmentIdx: 0,
        });
      }
      return {
        id: "stage-var-speed",
        name: "Variable Speed Stage",
        dayIndex: 1,
        stageOrder: 0,
        activityType: "cycling",
        color: "#38bdf8",
        transition: "tent",
        distanceM: dist,
        elevationGainM: 200,
        movingSeconds: elapsed,
        elapsedSeconds: elapsed,
        hasTimestamps: true,
        points,
      };
    }

    function ancestorScaleTransforms(el: HTMLElement, stopAt: HTMLElement): string[] {
      const transforms: string[] = [];
      let cur: HTMLElement | null = el;
      while (cur && cur !== stopAt) {
        if (cur.style.transform && cur.style.transform.includes("scale(")) {
          transforms.push(cur.style.transform);
        }
        cur = cur.parentElement;
      }
      return transforms;
    }

    function parseTransformScale(transform: string): number | null {
      const match = /scale\(([^)]+)\)/.exec(transform);
      return match ? parseFloat(match[1]!) : null;
    }

    it("sends constant baseZoom to map.jumpTo while scaling map-canvas-stage optically and keeping all overlays 1:1", () => {
      const stage = makeVariableSpeedStage();
      const stageLast = stage.points[stage.points.length - 1]!;
      const stageLonSpan = stageLast.lonUnwrapped - stage.points[0]!.lonUnwrapped;
      const stage2: TimelineStage = {
        ...makeVariableSpeedStage(),
        id: "stage-var-speed-2",
        stageOrder: 1,
        dayIndex: 2,
        transition: "none",
        points: makeVariableSpeedStage().points.map((pt) => ({
          ...pt,
          lon: pt.lon + stageLonSpan,
          lonUnwrapped: pt.lonUnwrapped + stageLonSpan,
          globalDistM: stage.distanceM + pt.cumDistM,
          globalElapsedS: stage.elapsedSeconds + pt.elapsedS,
          tsUtcMs: (pt.tsUtcMs ?? 0) + stage.elapsedSeconds * 1000,
        })),
      };

      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "follow-marker";
      spec.follow_zoom_mode = "adaptive";
      spec.timeline_mode = "recorded-time";
      spec.duration_seconds = 30;
      spec.intro_hold_seconds = 0;
      spec.outro_hold_seconds = 0;
      spec.color_by = "grade";
      spec.show_chapter_cards = true;
      spec.show_overnight_stops = true;
      spec.show_photos = true;
      spec.photo_card_style = "polaroid";
      spec.show_climb_callouts = true;
      spec.climb_callout_duration_s = 0;
      spec.is_preview = true;

      const slowPt = stage.points[10]!;
      const photo: MatchedPhoto = {
        id: "opt-photo-1",
        caption: "Optical Stop",
        width: 400,
        height: 300,
        takenAtUtc: null,
        takenAtMs: null,
        lat: slowPt.lat,
        lon: slowPt.lon,
        matchedPosition: [slowPt.lon, slowPt.lat],
        pinPosition: [slowPt.lon, slowPt.lat],
        matchedProgress: 0.05,
        matchMethod: "gps",
        src: "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
      };
      const activePhoto: ActivePhotoDisplay = {
        photo,
        opacity: 1,
        scale: 1,
        kenBurnsScale: 1,
        elapsedInDisplayS: 1,
        displayDurationS: 3,
      };
      const climb: ClimbHighlightOut = {
        id: "opt-climb-1",
        stage_id: stage.id,
        name: "Optical Ridge",
        summit_name: "Optical Ridge",
        category: "Cat 2",
        start_dist_m: 100,
        end_dist_m: 800,
        start_progress: 0.01,
        end_progress: 0.05,
        summit_progress: 0.05,
        summit_lat: slowPt.lat,
        summit_lon: slowPt.lon,
        summit_elev_m: 950,
        distance_m: 700,
        elevation_gain_m: 80,
        avg_grade_pct: 6,
        max_grade_pct: 9,
        fiets_score: 4,
      };

      const { rerender } = render(
        <TripStageCanvas
          stages={[stage, stage2]}
          spec={spec}
          progressRatio={0.08}
          durationS={30}
          travelDurationS={30}
          isPreview={true}
          matchedPhotos={[photo]}
          activePhoto={activePhoto}
          climbs={[climb]}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );

      const frame = screen.getByTestId("deterministic-map-frame");
      const mapStage = screen.getByTestId("map-canvas-stage");
      const slowScale = parseFloat(frame.getAttribute("data-optical-scale") ?? "1");
      const slowMapZoom = parseFloat(frame.getAttribute("data-map-zoom") ?? "0");
      const slowFollowZoom = parseFloat(frame.getAttribute("data-follow-zoom") ?? "0");
      const slowJumpZoom = mockState.jumpToCalls[mockState.jumpToCalls.length - 1]?.zoom;

      expect(slowScale).toBeGreaterThan(1.2);
      expect(slowScale).toBeLessThanOrEqual(1.5001);
      expect(slowJumpZoom).toBeCloseTo(slowMapZoom, 3);
      expect(slowFollowZoom).toBeCloseTo(slowMapZoom + Math.log2(slowScale), 2);
      expect(parseTransformScale(mapStage.style.transform)).toBeCloseTo(slowScale, 4);
      expect(mapStage.style.transformOrigin).toBe("50% 50%");

      const opticalTransform = mapStage.style.transform;
      for (const testId of [
        "statistics-hud",
        "color-by-legend",
        "photo-stop-card",
        "preview-watermark",
        "map-attribution",
        "climb-callout-opt-climb-1",
        "photo-pin-opt-photo-1",
      ]) {
        const el = screen.getByTestId(testId);
        expect(ancestorScaleTransforms(el, frame)).not.toContain(opticalTransform);
      }

      const chapterCard = screen.queryByTestId("chapter-card");
      if (chapterCard) {
        expect(ancestorScaleTransforms(chapterCard, frame)).not.toContain(opticalTransform);
      }

      rerender(
        <TripStageCanvas
          stages={[stage, stage2]}
          spec={spec}
          progressRatio={0.88}
          durationS={30}
          travelDurationS={30}
          isPreview={true}
          matchedPhotos={[photo]}
          activePhoto={activePhoto}
          climbs={[climb]}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );

      const fastScale = parseFloat(frame.getAttribute("data-optical-scale") ?? "1");
      const fastMapZoom = parseFloat(frame.getAttribute("data-map-zoom") ?? "0");
      const fastJumpZoom = mockState.jumpToCalls[mockState.jumpToCalls.length - 1]?.zoom;

      expect(fastMapZoom).toBeCloseTo(slowMapZoom, 3);
      expect(fastJumpZoom).toBeCloseTo(slowJumpZoom!, 6);
      expect(fastScale).toBeCloseTo(1.0, 3);
      expect(mapStage.style.transform).toBe("");

      rerender(
        <TripStageCanvas
          stages={[stage, stage2]}
          spec={spec}
          progressRatio={0.55}
          durationS={30}
          travelDurationS={30}
          isPreview={true}
          matchedPhotos={[photo]}
          climbs={[climb]}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      const stopMarker = screen.getByTestId(`stop-marker-${stage.id}`);
      expect(ancestorScaleTransforms(stopMarker, frame)).not.toContain(opticalTransform);
    });

    it("fades opticalScale to 1.0 under stageFocus override and caps effectiveFollowZoom at 18 with keyframeZoomOffset", () => {
      const stage = makeVariableSpeedStage();
      const baseSpec = createDefaultRenderSpecV2();
      baseSpec.camera_mode = "follow-marker";
      baseSpec.follow_zoom_mode = "adaptive";
      baseSpec.timeline_mode = "recorded-time";
      baseSpec.duration_seconds = 30;
      baseSpec.intro_hold_seconds = 0;
      baseSpec.outro_hold_seconds = 0;

      const { rerender } = render(
        <TripStageCanvas
          stages={[stage]}
          spec={baseSpec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );

      const frame = screen.getByTestId("deterministic-map-frame");
      const baselineScale = parseFloat(frame.getAttribute("data-optical-scale") ?? "1");
      const baselineMapZoom = parseFloat(frame.getAttribute("data-map-zoom") ?? "0");
      expect(baselineScale).toBeGreaterThan(1.2);

      const streetSpec = {
        ...baseSpec,
        stage_camera_overrides: {
          [stage.id]: {
            focus_mode: "street" as const,
            target_zoom: null,
            speed_multiplier: 1.0,
            transition_margin: 0.02,
          },
        },
      };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={streetSpec}
          progressRatio={0.5}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      const streetScale = parseFloat(frame.getAttribute("data-optical-scale") ?? "1");
      const streetJumpZoom = mockState.jumpToCalls[mockState.jumpToCalls.length - 1]?.zoom ?? 0;
      expect(streetScale).toBeCloseTo(1.0, 3);
      expect(streetJumpZoom).toBeGreaterThan(baselineMapZoom);

      const plusOffsetSpec = {
        ...baseSpec,
        camera_keyframes: [
          {
            progress: 0.15,
            camera_mode: "follow-marker" as const,
            camera_preset: "dynamic-3d" as const,
            pitch_deg: 35,
            bearing_offset_deg: 0,
            zoom_offset: 2.0,
            speed_multiplier: 1.0,
            label: "Plus",
          },
        ],
      };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={plusOffsetSpec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      const plusMapZoom = parseFloat(frame.getAttribute("data-map-zoom") ?? "0");
      const plusFollowZoom = parseFloat(frame.getAttribute("data-follow-zoom") ?? "0");
      const plusJumpZoom = mockState.jumpToCalls[mockState.jumpToCalls.length - 1]?.zoom ?? 0;
      expect(plusJumpZoom).toBeCloseTo(plusMapZoom, 3);
      expect(plusMapZoom).toBeCloseTo(Math.min(18, baselineMapZoom + 2.0), 2);
      expect(plusFollowZoom).toBeLessThanOrEqual(18);

      const capSpec = {
        ...baseSpec,
        follow_zoom_offset: 3,
        camera_keyframes: [
          {
            progress: 0.15,
            camera_mode: "follow-marker" as const,
            camera_preset: "dynamic-3d" as const,
            pitch_deg: 35,
            bearing_offset_deg: 0,
            zoom_offset: 3.0,
            speed_multiplier: 1.0,
            label: "Cap",
          },
        ],
      };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={capSpec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      const cappedFollowZoom = parseFloat(frame.getAttribute("data-follow-zoom") ?? "0");
      expect(cappedFollowZoom).toBeLessThanOrEqual(18);

      const minusOffsetSpec = {
        ...baseSpec,
        camera_keyframes: [
          {
            progress: 0.15,
            camera_mode: "follow-marker" as const,
            camera_preset: "dynamic-3d" as const,
            pitch_deg: 35,
            bearing_offset_deg: 0,
            zoom_offset: -1.0,
            speed_multiplier: 1.0,
            label: "Minus",
          },
        ],
      };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={minusOffsetSpec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      const minusMapZoom = parseFloat(frame.getAttribute("data-map-zoom") ?? "0");
      expect(minusMapZoom).toBeCloseTo(Math.max(3, baselineMapZoom - 1.0), 2);
    });

    it("composes cinematicMapZoom outer wrapper with opticalScale inner map-canvas-stage cleanly", () => {
      const stage = makeVariableSpeedStage();
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "follow-marker";
      spec.follow_zoom_mode = "adaptive";
      spec.timeline_mode = "recorded-time";
      spec.duration_seconds = 30;
      spec.intro_hold_seconds = 0;
      spec.outro_hold_seconds = 0;
      spec.show_photos = true;
      spec.photo_card_style = "cinematic_stop";

      const slowPt = stage.points[10]!;
      const photo: MatchedPhoto = {
        id: "cin-photo-1",
        caption: "Cinematic Optical Stop",
        width: 400,
        height: 300,
        takenAtUtc: null,
        takenAtMs: null,
        lat: slowPt.lat,
        lon: slowPt.lon,
        matchedPosition: [slowPt.lon, slowPt.lat],
        pinPosition: [slowPt.lon, slowPt.lat],
        matchedProgress: 0.12,
        matchMethod: "gps",
        src: "data:image/gif;base64,R0lGODlhAQABAAAAACw=",
      };
      const activePhoto: ActivePhotoDisplay = {
        photo,
        opacity: 1,
        scale: 1,
        kenBurnsScale: 1.05,
        elapsedInDisplayS: 1.5,
        displayDurationS: 3,
      };

      render(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.12}
          durationS={30}
          travelDurationS={30}
          matchedPhotos={[photo]}
          activePhoto={activePhoto}
          cinematicMapZoom={0.5}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );

      const frame = screen.getByTestId("deterministic-map-frame");
      const opticalViewport = screen.getByTestId("map-optical-viewport");
      const mapStage = screen.getByTestId("map-canvas-stage");
      const outerWrapper = opticalViewport.parentElement as HTMLElement;
      const opticalScale = parseFloat(frame.getAttribute("data-optical-scale") ?? "1");

      expect(opticalScale).toBeGreaterThan(1.2);
      expect(outerWrapper.style.transform).toBe(`scale(${1 + 0.65 * 0.5})`);
      expect(outerWrapper.style.transformOrigin).toMatch(/^\d+(\.\d+)?px \d+(\.\d+)?px$/);
      expect(parseTransformScale(mapStage.style.transform)).toBeCloseTo(opticalScale, 4);
      expect(mapStage.style.transformOrigin).toBe("50% 50%");
    });

    it("calls setPixelRatio only on mode or viewport size changes, never on progressRatio, and suppresses move from triggering manualCamera", () => {
      const stage = makeVariableSpeedStage();
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "follow-marker";
      spec.follow_zoom_mode = "adaptive";
      spec.timeline_mode = "recorded-time";
      spec.duration_seconds = 30;
      spec.intro_hold_seconds = 0;
      spec.outro_hold_seconds = 0;

      const { rerender } = render(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.1}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );

      expect(mockState.mapInitOptions[0]?.pixelRatio).toBe(1.5);
      expect(mockState.setPixelRatioCalls).toEqual([]);

      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.35}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.75}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      expect(mockState.setPixelRatioCalls).toEqual([]);

      const fixedSpec = { ...spec, follow_zoom_mode: "fixed" as const };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={fixedSpec}
          progressRatio={0.75}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      expect(mockState.setPixelRatioCalls).toEqual([1]);

      const adaptiveAgainSpec = { ...spec, follow_zoom_mode: "adaptive" as const };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={adaptiveAgainSpec}
          progressRatio={0.75}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 1920, height: 1080 }}
        />,
      );
      expect(mockState.setPixelRatioCalls).toEqual([1, 1.5]);

      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={adaptiveAgainSpec}
          progressRatio={0.75}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 3840, height: 2160 }}
        />,
      );
      expect(mockState.setPixelRatioCalls).toEqual([1, 1.5, 1]);

      const jumpCountBefore = mockState.jumpToCalls.length;
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={adaptiveAgainSpec}
          progressRatio={0.2}
          durationS={30}
          travelDurationS={30}
          renderMode="deterministic"
          exactSize={{ width: 3840, height: 2160 }}
        />,
      );
      expect(mockState.jumpToCalls.length).toBeGreaterThan(jumpCountBefore);
      expect(mockState.setPixelRatioCalls).toEqual([1, 1.5, 1]);
    });

    it("does not activate manualCamera in interactive mode when setPixelRatio emits a move event", () => {
      const stage = makeVariableSpeedStage();
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "follow-marker";
      spec.follow_zoom_mode = "adaptive";
      spec.timeline_mode = "recorded-time";
      spec.duration_seconds = 30;
      spec.intro_hold_seconds = 0;
      spec.outro_hold_seconds = 0;

      const { rerender } = render(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="interactive"
          exactSize={{ width: 960, height: 540 }}
        />,
      );

      mockState.zoom = 7.77;
      mockState.center = [12.34, 48.56];
      const solveCountBefore = mockState.solveInputs.length;

      const fixedSpec = { ...spec, follow_zoom_mode: "fixed" as const };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={fixedSpec}
          progressRatio={0.15}
          durationS={30}
          travelDurationS={30}
          renderMode="interactive"
          exactSize={{ width: 960, height: 540 }}
        />,
      );

      expect(mockState.setPixelRatioCalls.length).toBeGreaterThanOrEqual(1);
      const latestSolve = mockState.solveInputs[mockState.solveInputs.length - 1] as {
        followCamera?: { zoom?: number; center?: [number, number] };
      };
      expect(mockState.solveInputs.length).toBeGreaterThan(solveCountBefore);
      expect(latestSolve.followCamera?.zoom).not.toBeCloseTo(7.77, 2);
      expect(latestSolve.followCamera?.center?.[0]).not.toBeCloseTo(12.34, 2);
    });

    it("syncs interleaved deck drawing buffer size when setPixelRatio or map resize changes the canvas buffer", () => {
      const stage = makeVariableSpeedStage();
      const spec = createDefaultRenderSpecV2();
      spec.camera_mode = "fit-track";
      spec.follow_zoom_mode = "adaptive";
      spec.timeline_mode = "recorded-time";
      spec.duration_seconds = 30;
      spec.intro_hold_seconds = 0;
      spec.outro_hold_seconds = 0;

      const { rerender } = render(
        <TripStageCanvas
          stages={[stage]}
          spec={spec}
          progressRatio={0.2}
          durationS={30}
          travelDurationS={30}
          renderMode="interactive"
          exactSize={{ width: 960, height: 540 }}
        />,
      );

      expect(mockState.setDrawingBufferSizeCalls).toEqual([]);

      const followSpec = { ...spec, camera_mode: "follow-marker" as const };
      rerender(
        <TripStageCanvas
          stages={[stage]}
          spec={followSpec}
          progressRatio={0.2}
          durationS={30}
          travelDurationS={30}
          renderMode="interactive"
          exactSize={{ width: 960, height: 540 }}
        />,
      );

      expect(mockState.setPixelRatioCalls).toEqual([1.5]);
      expect(mockState.setDrawingBufferSizeCalls).toEqual([[1440, 810]]);
      expect(mockState.deckDrawingBufferSize).toEqual([1440, 810]);
      expect(mockState.deckRedrawCalls).toEqual(["Canvas resized"]);

      mockState.mapCanvasSize = [1920, 1080];
      act(() => {
        mockState.emit?.("resize");
      });
      expect(mockState.setDrawingBufferSizeCalls).toEqual([
        [1440, 810],
        [1920, 1080],
      ]);

      const callsBeforeNoopRender = mockState.setDrawingBufferSizeCalls.length;
      act(() => {
        mockState.emit?.("render");
      });
      expect(mockState.setDrawingBufferSizeCalls.length).toBe(callsBeforeNoopRender);
    });
  });
});
