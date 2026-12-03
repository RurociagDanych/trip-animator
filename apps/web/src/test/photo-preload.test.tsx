import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PhotoPreloadBar } from "../components/stage/PhotoPreloadBar";
import {
  createPhotoPreloadStore,
  selectPreviewPhotoUrls,
  usePhotoPreloader,
  type PhotoPreloaderOptions,
  type PreloadImageLike,
} from "../lib/geo/photo-preload";
import type { MatchedPhoto } from "../lib/geo/photos";

interface Deferred<T = void> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function createDeferred<T = void>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function itemAt<T>(items: readonly T[], index: number): T {
  const item = items[index];
  if (item === undefined) {
    throw new Error(`Expected item at index ${index}`);
  }
  return item;
}

interface MockImageRecord extends PreloadImageLike {
  crossOrigin?: string | null;
  decodeCalls: number;
  decodeDeferred: Deferred<void> | null;
  triggerLoad: () => void;
  triggerError: () => void;
}

function createMockImageFactory(config?: {
  omitDecode?: boolean;
  syncCacheHit?: boolean;
  fireLoadOnSrc?: boolean;
}) {
  const created: MockImageRecord[] = [];

  const createImage = (): PreloadImageLike => {
    let currentSrc = "";
    const record: MockImageRecord = {
      get src() {
        return currentSrc;
      },
      set src(value: string) {
        currentSrc = value;
        if (config?.syncCacheHit) {
          record.complete = true;
          record.naturalWidth = 1200;
        }
        if (config?.fireLoadOnSrc) {
          record.onload?.();
        }
      },
      complete: false,
      naturalWidth: 0,
      onload: null,
      onerror: null,
      decodeCalls: 0,
      decodeDeferred: null,
      triggerLoad() {
        record.complete = true;
        record.naturalWidth = 1200;
        record.onload?.();
      },
      triggerError() {
        record.onerror?.();
      },
    };

    if (!config?.omitDecode) {
      record.decode = () => {
        record.decodeCalls += 1;
        const deferred = createDeferred<void>();
        record.decodeDeferred = deferred;
        return deferred.promise;
      };
    }

    created.push(record);
    return record;
  };

  return { created, createImage };
}

function makeMatchedPhoto(
  id: string,
  src: string,
  matchedProgress: number | null,
): MatchedPhoto {
  return {
    id,
    caption: null,
    width: 1200,
    height: 800,
    takenAtUtc: null,
    takenAtMs: null,
    lat: null,
    lon: null,
    matchedPosition: matchedProgress === null ? null : [19.9, 50.0],
    pinPosition: matchedProgress === null ? null : [19.9, 50.0],
    matchedProgress,
    matchMethod: matchedProgress === null ? "unmatched" : "gps",
    src,
  };
}

function installMockGlobalImage() {
  const originalImage = globalThis.Image;
  const instances: MockImageRecord[] = [];

  class FakeGlobalImage implements PreloadImageLike {
    private _src = "";
    complete = false;
    naturalWidth = 0;
    onload: ((event?: unknown) => void) | null = null;
    onerror: ((event?: unknown) => void) | null = null;
    crossOrigin: string | null | undefined = undefined;
    decodeCalls = 0;
    decodeDeferred: Deferred<void> | null = null;

    constructor() {
      instances.push(this);
    }

    get src(): string {
      return this._src;
    }

    set src(value: string) {
      this._src = value;
    }

    decode(): Promise<void> {
      this.decodeCalls += 1;
      const deferred = createDeferred<void>();
      this.decodeDeferred = deferred;
      return deferred.promise;
    }

    triggerLoad(): void {
      this.complete = true;
      this.naturalWidth = 1200;
      this.onload?.();
    }

    triggerError(): void {
      this.onerror?.();
    }
  }

  Object.defineProperty(globalThis, "Image", {
    configurable: true,
    writable: true,
    value: FakeGlobalImage,
  });

  return {
    instances,
    restore() {
      Object.defineProperty(globalThis, "Image", {
        configurable: true,
        writable: true,
        value: originalImage,
      });
    },
  };
}

async function flushMicrotasks(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}

describe("selectPreviewPhotoUrls", () => {
  it("filters empty src, excludes unmatched photos, and deduplicates in route order", () => {
    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/1.jpg?variant=thumb", 0.1),
      makeMatchedPhoto("p2", "", 0.2),
      makeMatchedPhoto("p3", "https://cdn.example.com/unmatched.jpg?variant=thumb", null),
      makeMatchedPhoto("p4", "https://cdn.example.com/2.jpg?variant=thumb", 0.35),
      makeMatchedPhoto("p5", "https://cdn.example.com/1.jpg?variant=thumb", 0.5),
      makeMatchedPhoto("p6", "https://cdn.example.com/3.jpg?variant=thumb", 0.8),
    ];

    expect(selectPreviewPhotoUrls(photos)).toEqual([
      "https://cdn.example.com/1.jpg?variant=thumb",
      "https://cdn.example.com/2.jpg?variant=thumb",
      "https://cdn.example.com/3.jpg?variant=thumb",
    ]);
  });

  it("returns an empty array when no photos are eligible", () => {
    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "", 0.1),
      makeMatchedPhoto("p2", "https://cdn.example.com/unmatched.jpg", null),
    ];

    expect(selectPreviewPhotoUrls(photos)).toEqual([]);
  });
});

describe("createPhotoPreloadStore and usePhotoPreloader", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("enforces bounded concurrency of 4 for 10 URLs and starts the next request immediately on settle", async () => {
    const { created, createImage } = createMockImageFactory();
    const store = createPhotoPreloadStore();
    const urls = Array.from({ length: 10 }, (_, idx) => `https://cdn.example.com/photo-${idx + 1}.jpg`);

    store.sync(urls, { createImage });

    expect(created).toHaveLength(4);
    expect(created.map((img) => img.src)).toEqual(urls.slice(0, 4));
    expect(store.getSnapshot()).toEqual({
      total: 10,
      loaded: 0,
      failed: 0,
      settled: 0,
      isLoading: true,
      progressRatio: 0,
    });

    for (let i = 0; i < 10; i += 1) {
      const current = itemAt(created, i);
      current.triggerLoad();
      expect(current.decodeDeferred).not.toBeNull();
      current.decodeDeferred?.resolve();
      await flushMicrotasks();

      const expectedCreated = Math.min(10, i + 5);
      expect(created).toHaveLength(expectedCreated);
      expect(store.getSnapshot().settled).toBe(i + 1);
      expect(store.getSnapshot().loaded).toBe(i + 1);
    }

    expect(store.getSnapshot()).toEqual({
      total: 10,
      loaded: 10,
      failed: 0,
      settled: 10,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("awaits img.decode() before counting as settled and does not set crossOrigin", async () => {
    const { created, createImage } = createMockImageFactory();
    const store = createPhotoPreloadStore();

    store.sync(["https://cdn.example.com/a.jpg"], { createImage });
    expect(created).toHaveLength(1);
    const img = itemAt(created, 0);
    expect(img.crossOrigin).toBeUndefined();

    img.triggerLoad();
    expect(img.decodeCalls).toBe(1);
    expect(store.getSnapshot().settled).toBe(0);
    expect(store.getSnapshot().isLoading).toBe(true);

    img.decodeDeferred?.resolve();
    await flushMicrotasks();

    expect(store.getSnapshot()).toEqual({
      total: 1,
      loaded: 1,
      failed: 0,
      settled: 1,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("counts rejected decode() as settled so loading never stalls", async () => {
    const { created, createImage } = createMockImageFactory();
    const store = createPhotoPreloadStore();

    store.sync(["https://cdn.example.com/decode-fail.jpg"], { createImage });
    const img = itemAt(created, 0);
    img.triggerLoad();
    img.decodeDeferred?.reject(new Error("decode failed"));
    await flushMicrotasks();

    expect(store.getSnapshot()).toEqual({
      total: 1,
      loaded: 1,
      failed: 0,
      settled: 1,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("falls back cleanly when img.decode is missing", () => {
    const { created, createImage } = createMockImageFactory({ omitDecode: true });
    const store = createPhotoPreloadStore();

    store.sync(["https://cdn.example.com/no-decode.jpg"], { createImage });
    const img = itemAt(created, 0);
    expect(img.decode).toBeUndefined();
    expect(store.getSnapshot().isLoading).toBe(true);

    img.triggerLoad();

    expect(store.getSnapshot()).toEqual({
      total: 1,
      loaded: 1,
      failed: 0,
      settled: 1,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("advances settled on onerror and timeout so loading completes", () => {
    vi.useFakeTimers();
    const { created, createImage } = createMockImageFactory();
    const store = createPhotoPreloadStore();

    store.sync(
      ["https://cdn.example.com/error.jpg", "https://cdn.example.com/timeout.jpg"],
      { createImage, timeoutMs: 2_000 },
    );
    expect(created).toHaveLength(2);

    itemAt(created, 0).triggerError();
    expect(store.getSnapshot()).toEqual({
      total: 2,
      loaded: 0,
      failed: 1,
      settled: 1,
      isLoading: true,
      progressRatio: 0.5,
    });

    vi.advanceTimersByTime(1_999);
    expect(store.getSnapshot().settled).toBe(1);

    vi.advanceTimersByTime(1);
    expect(store.getSnapshot()).toEqual({
      total: 2,
      loaded: 0,
      failed: 2,
      settled: 2,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("times out if decode() hangs past timeoutMs", () => {
    vi.useFakeTimers();
    const { created, createImage } = createMockImageFactory();
    const store = createPhotoPreloadStore();

    store.sync(["https://cdn.example.com/hang-decode.jpg"], {
      createImage,
      timeoutMs: 1_000,
    });

    const img = itemAt(created, 0);
    img.triggerLoad();
    expect(img.decodeCalls).toBe(1);
    expect(store.getSnapshot().settled).toBe(0);

    vi.advanceTimersByTime(1_000);
    expect(store.getSnapshot()).toEqual({
      total: 1,
      loaded: 0,
      failed: 1,
      settled: 1,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("handles synchronous cache hits once without double-counting", async () => {
    const { created, createImage } = createMockImageFactory({
      syncCacheHit: true,
      fireLoadOnSrc: true,
    });
    const store = createPhotoPreloadStore();

    store.sync(["https://cdn.example.com/cached.jpg"], { createImage });
    expect(created).toHaveLength(1);
    const img = itemAt(created, 0);
    expect(img.decodeCalls).toBe(1);

    img.triggerLoad();
    expect(img.decodeCalls).toBe(1);

    img.decodeDeferred?.resolve();
    await flushMicrotasks();

    expect(store.getSnapshot()).toEqual({
      total: 1,
      loaded: 1,
      failed: 0,
      settled: 1,
      isLoading: false,
      progressRatio: 1,
    });

    store.dispose();
  });

  it("retains loaded bitmaps with zero new loads or flicker on identical/reordered URLs and starts at 2/3 when appending", async () => {
    const { created, createImage } = createMockImageFactory();
    const options: PhotoPreloaderOptions = { createImage };

    const { result, rerender } = renderHook(
      ({ urls, enabled }) => usePhotoPreloader(urls, enabled, options),
      {
        initialProps: {
          urls: ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"],
          enabled: true,
        },
      },
    );

    expect(created).toHaveLength(2);
    expect(result.current.isLoading).toBe(true);

    await act(async () => {
      const first = itemAt(created, 0);
      const second = itemAt(created, 1);
      first.triggerLoad();
      first.decodeDeferred?.resolve();
      second.triggerLoad();
      second.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(result.current).toEqual({
      total: 2,
      loaded: 2,
      failed: 0,
      settled: 2,
      isLoading: false,
      progressRatio: 1,
    });

    rerender({
      urls: ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"],
      enabled: true,
    });
    expect(created).toHaveLength(2);
    expect(result.current.isLoading).toBe(false);

    rerender({
      urls: ["https://cdn.example.com/2.jpg", "https://cdn.example.com/1.jpg"],
      enabled: true,
    });
    expect(created).toHaveLength(2);
    expect(result.current.isLoading).toBe(false);

    rerender({
      urls: [
        "https://cdn.example.com/1.jpg",
        "https://cdn.example.com/2.jpg",
        "https://cdn.example.com/3.jpg",
      ],
      enabled: true,
    });

    expect(created).toHaveLength(3);
    const third = itemAt(created, 2);
    expect(third.src).toBe("https://cdn.example.com/3.jpg");
    expect(result.current).toEqual({
      total: 3,
      loaded: 2,
      failed: 0,
      settled: 2,
      isLoading: true,
      progressRatio: 2 / 3,
    });

    await act(async () => {
      third.triggerLoad();
      third.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(result.current).toEqual({
      total: 3,
      loaded: 3,
      failed: 0,
      settled: 3,
      isLoading: false,
      progressRatio: 1,
    });
  });

  it("cancels pending handlers and timers cleanly on unmount", () => {
    vi.useFakeTimers();
    const clearTimeoutSpy = vi.spyOn(window, "clearTimeout");
    const { created, createImage } = createMockImageFactory();
    const options: PhotoPreloaderOptions = { createImage, timeoutMs: 5_000 };

    const { unmount } = renderHook(
      ({ urls, enabled }) => usePhotoPreloader(urls, enabled, options),
      {
        initialProps: {
          urls: ["https://cdn.example.com/pending.jpg"],
          enabled: true,
        },
      },
    );

    expect(created).toHaveLength(1);
    const pending = itemAt(created, 0);
    expect(pending.onload).not.toBeNull();
    expect(pending.onerror).not.toBeNull();

    unmount();

    expect(pending.onload).toBeNull();
    expect(pending.onerror).toBeNull();
    expect(clearTimeoutSpy).toHaveBeenCalled();

    expect(() => {
      vi.advanceTimersByTime(10_000);
      pending.triggerLoad();
      pending.triggerError();
    }).not.toThrow();

    clearTimeoutSpy.mockRestore();
  });

  it("cancels old variant loads and tracks new progress when switching thumb to full", async () => {
    const { created, createImage } = createMockImageFactory();
    const options: PhotoPreloaderOptions = { createImage };

    const { result, rerender } = renderHook(
      ({ urls, enabled }) => usePhotoPreloader(urls, enabled, options),
      {
        initialProps: {
          urls: [
            "https://cdn.example.com/p1?variant=thumb",
            "https://cdn.example.com/p2?variant=thumb",
          ],
          enabled: true,
        },
      },
    );

    expect(created).toHaveLength(2);
    const oldImg0 = itemAt(created, 0);
    const oldImg1 = itemAt(created, 1);

    rerender({
      urls: [
        "https://cdn.example.com/p1?variant=full",
        "https://cdn.example.com/p2?variant=full",
      ],
      enabled: true,
    });

    expect(oldImg0.onload).toBeNull();
    expect(oldImg0.onerror).toBeNull();
    expect(oldImg1.onload).toBeNull();
    expect(oldImg1.onerror).toBeNull();

    expect(created).toHaveLength(4);
    const newImg0 = itemAt(created, 2);
    const newImg1 = itemAt(created, 3);
    expect(newImg0.src).toBe("https://cdn.example.com/p1?variant=full");
    expect(newImg1.src).toBe("https://cdn.example.com/p2?variant=full");
    expect(result.current).toEqual({
      total: 2,
      loaded: 0,
      failed: 0,
      settled: 0,
      isLoading: true,
      progressRatio: 0,
    });

    await act(async () => {
      newImg0.triggerLoad();
      newImg0.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(result.current).toEqual({
      total: 2,
      loaded: 1,
      failed: 0,
      settled: 1,
      isLoading: true,
      progressRatio: 0.5,
    });

    await act(async () => {
      newImg1.triggerLoad();
      newImg1.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(result.current).toEqual({
      total: 2,
      loaded: 2,
      failed: 0,
      settled: 2,
      isLoading: false,
      progressRatio: 1,
    });
  });
});

describe("PhotoPreloadBar", () => {
  let restoreImage: (() => void) | null = null;

  afterEach(() => {
    restoreImage?.();
    restoreImage = null;
    vi.useRealTimers();
  });

  it("renders ARIA progressbar, label, fill width, and unmounts once all photos settle", async () => {
    const mock = installMockGlobalImage();
    restoreImage = mock.restore;

    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/1.jpg?variant=thumb", 0.2),
      makeMatchedPhoto("p2", "https://cdn.example.com/2.jpg?variant=thumb", 0.6),
    ];

    render(<PhotoPreloadBar photos={photos} enabled className="px-3" />);

    const bar = screen.getByTestId("photo-preload-bar");
    expect(bar).toHaveClass("px-3");
    expect(bar).toHaveTextContent("Loading photos 0/2");

    const progressbar = screen.getByRole("progressbar", { name: "Loading preview photos" });
    expect(progressbar).toHaveAttribute("aria-valuemin", "0");
    expect(progressbar).toHaveAttribute("aria-valuemax", "2");
    expect(progressbar).toHaveAttribute("aria-valuenow", "0");

    const fill = screen.getByTestId("photo-preload-fill");
    expect(fill).toHaveStyle({ width: "0%" });
    expect(mock.instances).toHaveLength(2);
    const first = itemAt(mock.instances, 0);
    const second = itemAt(mock.instances, 1);
    expect(first.crossOrigin).toBeUndefined();

    await act(async () => {
      first.triggerLoad();
      first.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(screen.getByTestId("photo-preload-bar")).toHaveTextContent("Loading photos 1/2");
    expect(progressbar).toHaveAttribute("aria-valuenow", "1");
    expect(screen.getByTestId("photo-preload-fill")).toHaveStyle({ width: "50%" });

    await act(async () => {
      second.triggerLoad();
      second.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();
  });

  it("hides immediately and triggers 0 loads when enabled is false", () => {
    const mock = installMockGlobalImage();
    restoreImage = mock.restore;

    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/1.jpg?variant=thumb", 0.2),
    ];

    render(<PhotoPreloadBar photos={photos} enabled={false} />);

    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();
    expect(mock.instances).toHaveLength(0);
  });

  it("hides immediately when enabled toggles from true to false mid-load", () => {
    const mock = installMockGlobalImage();
    restoreImage = mock.restore;

    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/1.jpg?variant=thumb", 0.2),
      makeMatchedPhoto("p2", "https://cdn.example.com/2.jpg?variant=thumb", 0.6),
    ];

    const { rerender } = render(<PhotoPreloadBar photos={photos} enabled />);
    expect(screen.getByTestId("photo-preload-bar")).toBeInTheDocument();
    expect(mock.instances).toHaveLength(2);

    rerender(<PhotoPreloadBar photos={photos} enabled={false} />);

    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();
    expect(itemAt(mock.instances, 0).onload).toBeNull();
    expect(itemAt(mock.instances, 1).onload).toBeNull();
  });

  it("unmounts cleanly when photos fail or time out", () => {
    vi.useFakeTimers();
    const mock = installMockGlobalImage();
    restoreImage = mock.restore;

    const photos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/err.jpg", 0.1),
      makeMatchedPhoto("p2", "https://cdn.example.com/slow.jpg", 0.5),
    ];

    render(<PhotoPreloadBar photos={photos} enabled />);
    expect(screen.getByTestId("photo-preload-bar")).toHaveTextContent("Loading photos 0/2");

    act(() => {
      itemAt(mock.instances, 0).triggerError();
    });
    expect(screen.getByTestId("photo-preload-bar")).toHaveTextContent("Loading photos 1/2");
    expect(screen.getByTestId("photo-preload-fill")).toHaveStyle({ width: "50%" });

    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();
  });

  it("shows progress for new variant URLs when switching from thumb to full", async () => {
    const mock = installMockGlobalImage();
    restoreImage = mock.restore;

    const thumbPhotos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/p1?variant=thumb", 0.2),
      makeMatchedPhoto("p2", "https://cdn.example.com/p2?variant=thumb", 0.7),
    ];

    const { rerender } = render(<PhotoPreloadBar photos={thumbPhotos} enabled />);

    await act(async () => {
      const thumb0 = itemAt(mock.instances, 0);
      const thumb1 = itemAt(mock.instances, 1);
      thumb0.triggerLoad();
      thumb0.decodeDeferred?.resolve();
      thumb1.triggerLoad();
      thumb1.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();

    const fullPhotos: MatchedPhoto[] = [
      makeMatchedPhoto("p1", "https://cdn.example.com/p1?variant=full", 0.2),
      makeMatchedPhoto("p2", "https://cdn.example.com/p2?variant=full", 0.7),
    ];

    rerender(<PhotoPreloadBar photos={fullPhotos} enabled />);

    expect(screen.getByTestId("photo-preload-bar")).toHaveTextContent("Loading photos 0/2");
    expect(mock.instances).toHaveLength(4);
    const full0 = itemAt(mock.instances, 2);
    const full1 = itemAt(mock.instances, 3);
    expect(full0.src).toBe("https://cdn.example.com/p1?variant=full");
    expect(full1.src).toBe("https://cdn.example.com/p2?variant=full");

    await act(async () => {
      full0.triggerLoad();
      full0.decodeDeferred?.resolve();
      full1.triggerLoad();
      full1.decodeDeferred?.resolve();
      await flushMicrotasks();
    });

    expect(screen.queryByTestId("photo-preload-bar")).toBeNull();
  });
});
