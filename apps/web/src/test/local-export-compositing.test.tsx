import { render, waitFor } from "@testing-library/react";
import { forwardRef, useImperativeHandle } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createDefaultRenderSpecV2 } from "../lib/api/types";
import type { TripStageCanvasHandle } from "../components/stage/TripStageCanvas";

vi.mock("../components/stage/TripStageCanvas", () => ({
  TripStageCanvas: forwardRef<TripStageCanvasHandle, { width?: number; height?: number }>(
    function MockTripStageCanvas(_props, ref) {
      useImperativeHandle(ref, () => ({
        setRenderProgress: vi.fn(),
        waitForReady: vi.fn().mockResolvedValue(undefined),
        waitForFrameSettle: vi.fn().mockResolvedValue(undefined),
        redrawForLocalExport: vi.fn().mockResolvedValue(undefined),
      }));
      return (
        <div data-testid="deterministic-map-frame">
          <div data-testid="map-optical-viewport">
            <div data-testid="map-canvas-stage">
              <canvas data-testid="mock-map-canvas" width={1920} height={1080} />
            </div>
          </div>
          <div data-testid="statistics-hud">HUD 1:1</div>
        </div>
      );
    },
  ),
}));

import {
  LocalExportScene,
  resolveCompositeCanvasDrawBox,
} from "../components/local-export/LocalExportScene";

describe("resolveCompositeCanvasDrawBox", () => {
  it("computes identity draw box and clip rect at opticalScale = 1.0", () => {
    const rootBounds = { left: 0, top: 0, width: 1920, height: 1080 };
    const sourceRect = { left: 0, top: 0, width: 1920, height: 1080 };
    const clipRect = { left: 0, top: 0, width: 1920, height: 1080 };

    const box = resolveCompositeCanvasDrawBox(sourceRect, rootBounds, 1920, 1080, clipRect);
    expect(box.dx).toBe(0);
    expect(box.dy).toBe(0);
    expect(box.dw).toBe(1920);
    expect(box.dh).toBe(1080);
    expect(box.clip).toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
  });

  it("computes centered overscaled draw box (-480, -270, 2880, 1620) at opticalScale = 1.5 with viewport clip", () => {
    const rootBounds = { left: 100, top: 50, width: 1920, height: 1080 };
    const sourceRect = { left: 100 - 480, top: 50 - 270, width: 2880, height: 1620 };
    const clipRect = { left: 100, top: 50, width: 1920, height: 1080 };

    const box = resolveCompositeCanvasDrawBox(sourceRect, rootBounds, 1920, 1080, clipRect);
    expect(box.dx).toBe(-480);
    expect(box.dy).toBe(-270);
    expect(box.dw).toBe(2880);
    expect(box.dh).toBe(1620);
    expect(box.clip).toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
  });

  it("composes opticalScale = 1.4 with cinematicMapZoom = 0.5 around an off-center pivot", () => {
    const W = 1920;
    const H = 1080;
    const opticalScale = 1.4;
    const outerScale = 1 + 0.5;
    const pivotX = 640;
    const pivotY = 420;

    const innerLeft = W / 2 - (W * opticalScale) / 2;
    const innerTop = H / 2 - (H * opticalScale) / 2;
    const composedLeft = pivotX + (innerLeft - pivotX) * outerScale;
    const composedTop = pivotY + (innerTop - pivotY) * outerScale;
    const composedWidth = W * opticalScale * outerScale;
    const composedHeight = H * opticalScale * outerScale;

    const clipLeft = pivotX + (0 - pivotX) * outerScale;
    const clipTop = pivotY + (0 - pivotY) * outerScale;
    const clipWidth = W * outerScale;
    const clipHeight = H * outerScale;

    const rootBounds = { left: 20, top: 10, width: W, height: H };
    const sourceRect = {
      left: rootBounds.left + composedLeft,
      top: rootBounds.top + composedTop,
      width: composedWidth,
      height: composedHeight,
    };
    const clipRect = {
      left: rootBounds.left + clipLeft,
      top: rootBounds.top + clipTop,
      width: clipWidth,
      height: clipHeight,
    };

    const box = resolveCompositeCanvasDrawBox(sourceRect, rootBounds, W, H, clipRect);
    expect(box.dx).toBeCloseTo(composedLeft, 8);
    expect(box.dy).toBeCloseTo(composedTop, 8);
    expect(box.dw).toBeCloseTo(W * 2.1, 8);
    expect(box.dh).toBeCloseTo(H * 2.1, 8);
    expect(box.clip).not.toBeNull();
    expect(box.clip!.x).toBeCloseTo(clipLeft, 8);
    expect(box.clip!.y).toBeCloseTo(clipTop, 8);
    expect(box.clip!.width).toBeCloseTo(clipWidth, 8);
    expect(box.clip!.height).toBeCloseTo(clipHeight, 8);
  });
});

describe("LocalExportScene overlay compositing", () => {
  const originalImage = globalThis.Image;

  afterEach(() => {
    globalThis.Image = originalImage;
    vi.restoreAllMocks();
  });

  it("clips overscaled map canvas to map-optical-viewport and strips map-optical-viewport from serialized overlay SVG", async () => {
    const decodedSvgSources: string[] = [];
    class MockImage {
      src = "";
      async decode() {
        decodedSvgSources.push(decodeURIComponent(this.src));
      }
    }
    globalThis.Image = MockImage as unknown as typeof Image;

    const drawImageCalls: unknown[][] = [];
    const rectCalls: unknown[][] = [];
    const clipSpy = vi.fn();
    const fakeContext = {
      fillStyle: "",
      imageSmoothingEnabled: false,
      imageSmoothingQuality: "low",
      fillRect: vi.fn(),
      save: vi.fn(),
      restore: vi.fn(),
      beginPath: vi.fn(),
      rect: vi.fn((...args: unknown[]) => rectCalls.push(args)),
      clip: clipSpy,
      drawImage: vi.fn((...args: unknown[]) => drawImageCalls.push(args)),
    } as unknown as CanvasRenderingContext2D;

    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(fakeContext);

    const onReady = vi.fn();
    const onError = vi.fn();
    const controller = new AbortController();

    const { container } = render(
      <LocalExportScene
        spec={createDefaultRenderSpecV2()}
        stages={[]}
        matchedPhotos={[]}
        projectTitle="Optical Composite Test"
        width={1920}
        height={1080}
        onReady={onReady}
        onError={onError}
        signal={controller.signal}
      />,
    );

    const rootDiv = container.firstElementChild as HTMLDivElement;
    const viewportDiv = container.querySelector('[data-testid="map-optical-viewport"]') as HTMLElement;
    const mapCanvas = container.querySelector('[data-testid="mock-map-canvas"]') as HTMLCanvasElement;

    vi.spyOn(rootDiv, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 1920,
      height: 1080,
      right: 1920,
      bottom: 1080,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    vi.spyOn(viewportDiv, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 1920,
      height: 1080,
      right: 1920,
      bottom: 1080,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    vi.spyOn(mapCanvas, "getBoundingClientRect").mockReturnValue({
      left: -480,
      top: -270,
      width: 2880,
      height: 1620,
      right: 2400,
      bottom: 1350,
      x: -480,
      y: -270,
      toJSON: () => ({}),
    });

    await waitFor(() => expect(onReady).toHaveBeenCalledTimes(1));
    expect(onError).not.toHaveBeenCalled();

    rectCalls.length = 0;
    drawImageCalls.length = 0;
    decodedSvgSources.length = 0;
    clipSpy.mockClear();

    const { renderFrame } = onReady.mock.calls[0]![0] as {
      renderFrame: (index: number) => Promise<void>;
    };
    await renderFrame(0);

    expect(rectCalls).toContainEqual([0, 0, 1920, 1080]);
    expect(clipSpy).toHaveBeenCalledTimes(1);
    expect(drawImageCalls[0]).toEqual([mapCanvas, -480, -270, 2880, 1620]);

    expect(decodedSvgSources).toHaveLength(1);
    const svgXml = decodedSvgSources[0]!;
    expect(svgXml).not.toContain("map-optical-viewport");
    expect(svgXml).not.toContain("map-canvas-stage");
    expect(svgXml).toContain("statistics-hud");
  });
});
