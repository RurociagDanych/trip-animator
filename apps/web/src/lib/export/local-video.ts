import { BufferTarget, canEncodeVideo, CanvasSource, Mp4OutputFormat, Output, Quality } from "mediabunny";

type Encoding = "hardware-preferred" | "browser-default";

export const LOCAL_VIDEO_KEYFRAME_INTERVAL_S = 2;

const SOFTWARE_RENDERER = /swiftshader|llvmpipe|softpipe|software rasterizer|microsoft basic render/i;

export function computeLocalVideoBitrate(width: number, height: number, fps: number): number {
  if (![width, height, fps].every((value) => Number.isFinite(value) && value > 0)) return 2_000_000;
  const areaScale = (width * height) / (1080 * 1350);
  const fpsScale = Math.pow(fps / 30, 0.75);
  const rounded = Math.round((16_000_000 * areaScale * fpsScale) / 100_000) * 100_000;
  return Math.min(40_000_000, Math.max(2_000_000, rounded));
}

function hardwareAcceleration(encoding: Encoding) {
  return encoding === "hardware-preferred" ? "prefer-hardware" : "no-preference";
}

export async function probeLocalVideo(size: {
  width: number;
  height: number;
  fps: number;
}): Promise<
  | { supported: true; encoding: Encoding }
  | { supported: false; reason: string }
> {
  if (
    !Number.isFinite(size.width) ||
    !Number.isFinite(size.height) ||
    !Number.isFinite(size.fps) ||
    size.width <= 0 ||
    size.height <= 0 ||
    size.fps <= 0
  ) {
    return { supported: false, reason: "Video dimensions and frame rate must be positive numbers." };
  }

  let context: WebGL2RenderingContext | null = null;
  try {
    const probeCanvas = document.createElement("canvas");
    context = probeCanvas.getContext("webgl2", { failIfMajorPerformanceCaveat: true });
    if (!context) {
      return { supported: false, reason: "Accelerated WebGL is unavailable." };
    }
    const debugInfo = context.getExtension("WEBGL_debug_renderer_info");
    const renderer = debugInfo
      ? context.getParameter(debugInfo.UNMASKED_RENDERER_WEBGL)
      : "";
    if (typeof renderer === "string" && SOFTWARE_RENDERER.test(renderer)) {
      return { supported: false, reason: "A software WebGL renderer was detected." };
    }
  } catch {
    return { supported: false, reason: "Accelerated WebGL could not be initialized." };
  } finally {
    context?.getExtension("WEBGL_lose_context")?.loseContext();
  }

  if (typeof globalThis.VideoEncoder === "undefined") {
    return { supported: false, reason: "WebCodecs video encoding is unavailable." };
  }
  try {
    for (const encoding of ["hardware-preferred", "browser-default"] as const) {
      if (await canEncodeVideo("avc", {
        width: size.width,
        height: size.height,
        frameRate: size.fps,
        quality: new Quality({ bitrate: computeLocalVideoBitrate(size.width, size.height, size.fps), bitrateMode: "variable" }),
        latencyMode: "quality",
        hardwareAcceleration: hardwareAcceleration(encoding),
      })) return { supported: true, encoding };
    }
  } catch {
    return { supported: false, reason: "H.264 video encoding could not be probed." };
  }
  return { supported: false, reason: "H.264 video encoding is unavailable at this resolution and frame rate." };
}

export async function encodeLocalVideo(options: {
  canvas: HTMLCanvasElement;
  fps: number;
  encoding: Encoding;
  frameCount: number;
  renderFrame: (index: number) => Promise<void>;
  signal: AbortSignal;
  onProgress: (done: number) => void;
}): Promise<Blob> {
  const { canvas, fps, encoding, frameCount, renderFrame, signal, onProgress } = options;
  if (!Number.isFinite(fps) || fps <= 0 || !Number.isInteger(frameCount) || frameCount <= 0) {
    throw new RangeError("Frame rate and frame count must be positive numbers.");
  }
  if (canvas.width <= 0 || canvas.height <= 0) {
    throw new RangeError("Canvas dimensions must be positive.");
  }
  if (signal.aborted) throw new DOMException("Encoding was aborted.", "AbortError");

  const target = new BufferTarget();
  const output = new Output({
    format: new Mp4OutputFormat({ fastStart: "fragmented" }),
    target,
  });
  const source = new CanvasSource(canvas, {
    codec: "avc",
    quality: new Quality({ bitrate: computeLocalVideoBitrate(canvas.width, canvas.height, fps), bitrateMode: "variable" }),
    latencyMode: "quality",
    keyFrameInterval: LOCAL_VIDEO_KEYFRAME_INTERVAL_S,
    hardwareAcceleration: hardwareAcceleration(encoding),
  });
  output.addVideoTrack(source, { frameRate: fps });
  let abortHandler: (() => void) | undefined;
  const checkAborted = () => {
    if (signal.aborted) throw new DOMException("Encoding was aborted.", "AbortError");
  };
  try {
    const canceled = new Promise<never>((_, reject) => {
      abortHandler = () => reject(new DOMException("Encoding was aborted.", "AbortError"));
      signal.addEventListener("abort", abortHandler, { once: true });
    });
    await output.start();
    for (let index = 0; index < frameCount; index += 1) {
      checkAborted();
      await Promise.race([renderFrame(index), canceled]);
      checkAborted();
      await Promise.race([source.add(index / fps, 1 / fps), canceled]);
      onProgress(index + 1);
    }
    checkAborted();
    source.close();
    await Promise.race([output.finalize(), canceled]);
    const buffer = target.buffer;
    if (!buffer) throw new Error("MP4 output did not produce a buffer.");
    return new Blob([buffer], { type: "video/mp4" });
  } catch (error) {
    source.close();
    await output.cancel();
    throw error;
  } finally {
    if (abortHandler) signal.removeEventListener("abort", abortHandler);
  }
}
