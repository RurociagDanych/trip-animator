import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import type { MatchedPhoto } from "./photos";

export interface PreloadImageLike {
  src: string;
  complete?: boolean;
  naturalWidth?: number;
  onload: ((event?: unknown) => void) | null;
  onerror: ((event?: unknown) => void) | null;
  decode?: () => Promise<void>;
}

export interface PhotoPreloadState {
  total: number;
  loaded: number;
  failed: number;
  settled: number;
  isLoading: boolean;
  progressRatio: number;
}

export interface PhotoPreloaderOptions {
  concurrency?: number;
  timeoutMs?: number;
  createImage?: () => PreloadImageLike;
}

export interface PhotoPreloadStore {
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => PhotoPreloadState;
  sync: (urls: readonly string[], options?: PhotoPreloaderOptions) => void;
  dispose: () => void;
}

const DEFAULT_CONCURRENCY = 4;
const DEFAULT_TIMEOUT_MS = 15_000;

function createDefaultImage(): PreloadImageLike {
  return new Image() as unknown as PreloadImageLike;
}

const IDLE_STATE: PhotoPreloadState = {
  total: 0,
  loaded: 0,
  failed: 0,
  settled: 0,
  isLoading: false,
  progressRatio: 1,
};

export function selectPreviewPhotoUrls(photos: readonly MatchedPhoto[]): string[] {
  const seen = new Set<string>();
  const urls: string[] = [];
  for (const photo of photos) {
    if (photo.matchedProgress === null || photo.src.length === 0) {
      continue;
    }
    if (!seen.has(photo.src)) {
      seen.add(photo.src);
      urls.push(photo.src);
    }
  }
  return urls;
}

export function createPhotoPreloadStore(): PhotoPreloadStore {
  const listeners = new Set<() => void>();
  const loadedImages = new Map<string, PreloadImageLike>();
  const failedUrls = new Set<string>();
  const inFlight = new Set<() => void>();

  let queue: string[] = [];
  let activeUrls: string[] = [];
  let runToken = 0;
  let snapshot: PhotoPreloadState = IDLE_STATE;
  let currentConcurrency = DEFAULT_CONCURRENCY;
  let currentTimeoutMs = DEFAULT_TIMEOUT_MS;
  let currentCreateImage: () => PreloadImageLike = createDefaultImage;
  let pumping = false;

  const updateSnapshot = () => {
    const total = activeUrls.length;
    let loaded = 0;
    let failed = 0;
    for (const url of activeUrls) {
      if (loadedImages.has(url)) {
        loaded += 1;
      } else if (failedUrls.has(url)) {
        failed += 1;
      }
    }
    const settled = loaded + failed;
    const isLoading = total > 0 && settled < total;
    const progressRatio = total > 0 ? settled / total : 1;

    if (
      snapshot.total === total &&
      snapshot.loaded === loaded &&
      snapshot.failed === failed &&
      snapshot.settled === settled &&
      snapshot.isLoading === isLoading &&
      snapshot.progressRatio === progressRatio
    ) {
      return;
    }

    snapshot =
      total === 0
        ? IDLE_STATE
        : {
            total,
            loaded,
            failed,
            settled,
            isLoading,
            progressRatio,
          };

    for (const listener of listeners) {
      listener();
    }
  };

  const cancelInFlight = () => {
    const cancels = Array.from(inFlight);
    inFlight.clear();
    for (const cancel of cancels) {
      cancel();
    }
  };

  const startLoad = (url: string, token: number) => {
    const img = currentCreateImage();
    let finished = false;
    let decodeStarted = false;

    const finalize = (outcome: "loaded" | "failed") => {
      if (finished) {
        return;
      }
      finished = true;
      window.clearTimeout(timerId);
      img.onload = null;
      img.onerror = null;
      inFlight.delete(cancel);
      if (token !== runToken) {
        return;
      }
      if (outcome === "loaded") {
        loadedImages.set(url, img);
      } else {
        failedUrls.add(url);
      }
      updateSnapshot();
      pump(token);
    };

    const cancel = () => {
      if (finished) {
        return;
      }
      finished = true;
      window.clearTimeout(timerId);
      img.onload = null;
      img.onerror = null;
    };

    const handleLoad = () => {
      if (finished || decodeStarted) {
        return;
      }
      decodeStarted = true;
      img.onload = null;
      img.onerror = null;
      if (typeof img.decode === "function") {
        void img.decode().then(
          () => finalize("loaded"),
          () => finalize("loaded"),
        );
      } else {
        finalize("loaded");
      }
    };

    const timerId = window.setTimeout(() => finalize("failed"), currentTimeoutMs);
    inFlight.add(cancel);
    img.onload = handleLoad;
    img.onerror = () => finalize("failed");
    img.src = url;

    if (!finished && !decodeStarted && img.complete && (img.naturalWidth ?? 0) > 0) {
      handleLoad();
    }
  };

  const pump = (token: number) => {
    if (pumping) {
      return;
    }
    pumping = true;
    try {
      while (token === runToken && inFlight.size < currentConcurrency && queue.length > 0) {
        const nextUrl = queue.shift();
        if (nextUrl !== undefined) {
          startLoad(nextUrl, token);
        }
      }
    } finally {
      pumping = false;
    }
  };

  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  };

  const getSnapshot = () => snapshot;

  const sync = (urls: readonly string[], options?: PhotoPreloaderOptions) => {
    runToken += 1;
    const token = runToken;
    cancelInFlight();

    const nextSet = new Set<string>();
    const nextUrls: string[] = [];
    for (const url of urls) {
      if (url.length > 0 && !nextSet.has(url)) {
        nextSet.add(url);
        nextUrls.push(url);
      }
    }

    for (const url of Array.from(loadedImages.keys())) {
      if (!nextSet.has(url)) {
        loadedImages.delete(url);
      }
    }
    for (const url of Array.from(failedUrls)) {
      if (!nextSet.has(url)) {
        failedUrls.delete(url);
      }
    }

    activeUrls = nextUrls;
    queue = nextUrls.filter((url) => !loadedImages.has(url) && !failedUrls.has(url));
    const rawConcurrency = options?.concurrency;
    const rawTimeoutMs = options?.timeoutMs;
    currentConcurrency =
      rawConcurrency !== undefined && Number.isFinite(rawConcurrency)
        ? Math.max(1, Math.floor(rawConcurrency))
        : DEFAULT_CONCURRENCY;
    currentTimeoutMs =
      rawTimeoutMs !== undefined && Number.isFinite(rawTimeoutMs)
        ? Math.max(1, rawTimeoutMs)
        : DEFAULT_TIMEOUT_MS;
    currentCreateImage = options?.createImage ?? createDefaultImage;

    updateSnapshot();
    pump(token);
  };

  const dispose = () => {
    runToken += 1;
    cancelInFlight();
    loadedImages.clear();
    failedUrls.clear();
    queue = [];
    activeUrls = [];
    snapshot = IDLE_STATE;
  };

  return {
    subscribe,
    getSnapshot,
    sync,
    dispose,
  };
}

function canUseNativeImagePreload(): boolean {
  if (typeof Image !== "function") {
    return false;
  }
  const isJsdom = typeof navigator !== "undefined" && /jsdom/i.test(navigator.userAgent);
  if (isJsdom && typeof Image.prototype?.decode !== "function") {
    return false;
  }
  return true;
}

export function usePhotoPreloader(
  urls: readonly string[],
  enabled: boolean,
  options?: PhotoPreloaderOptions,
): PhotoPreloadState {
  const concurrency = options?.concurrency;
  const timeoutMs = options?.timeoutMs;
  const createImage = options?.createImage;

  const uniqueUrls = useMemo(() => {
    if (!enabled) {
      return [];
    }
    const seen = new Set<string>();
    const deduped: string[] = [];
    for (const url of urls) {
      if (url.length > 0 && !seen.has(url)) {
        seen.add(url);
        deduped.push(url);
      }
    }
    return deduped;
  }, [urls, enabled]);

  const canPreload =
    enabled &&
    uniqueUrls.length > 0 &&
    (Boolean(createImage) || canUseNativeImagePreload());

  const urlsKey = uniqueUrls.join("\0");
  const activeUrls = useMemo(
    () => (canPreload && urlsKey ? urlsKey.split("\0") : []),
    [canPreload, urlsKey],
  );

  const [store] = useState(createPhotoPreloadStore);
  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);

  useEffect(() => {
    store.sync(activeUrls, { concurrency, timeoutMs, createImage });
  }, [store, activeUrls, concurrency, timeoutMs, createImage]);

  useEffect(() => {
    return () => {
      store.dispose();
    };
  }, [store]);

  return canPreload ? snapshot : IDLE_STATE;
}
