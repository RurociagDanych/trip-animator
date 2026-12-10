/** Observes the dock size and derives viewport, frame and overlay scale. */
import { type RefObject, useLayoutEffect, useMemo, useState } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { fitResolutionPreset, frameInteriorSize, parseResolutionPreset } from "../../../lib/geo/format";

export interface UseStageViewportArgs {
  spec: RenderSpecV2;
  renderMode: "interactive" | "deterministic";
  exactSize: { width: number; height: number; } | undefined;
  wrapperRef: RefObject<HTMLDivElement | null>;
  shellRef: RefObject<HTMLDivElement | null>;
  creditStripPxRef: RefObject<number>;
  measureFitRef: RefObject<(() => void) | null>;
}

export function useStageViewport({ spec, renderMode, exactSize, wrapperRef, shellRef, creditStripPxRef, measureFitRef }: UseStageViewportArgs) {
  const [dockWidth, setDockWidth] = useState<number | null>(null);

  const [observedSize, setObservedSize] = useState<{ width: number; height: number } | null>(null);

  const [containerFit, setContainerFit] = useState<{ width: number; height: number } | null>(null);

  const fallbackResolution = useMemo(() => parseResolutionPreset(spec.resolution), [spec.resolution]);

  const viewportSize = useMemo(() => {
    if (renderMode === "deterministic" && exactSize) {
      return exactSize;
    }
    if (observedSize && observedSize.width > 0 && observedSize.height > 0) {
      return observedSize;
    }
    const aspect = fallbackResolution.width / Math.max(1, fallbackResolution.height);
    const width = 960;
    const height = Math.round(width / aspect);
    return { width, height };
  }, [renderMode, exactSize, observedSize, fallbackResolution]);

  const frameSize = useMemo(
    () => (renderMode === "deterministic" && exactSize ? exactSize : fallbackResolution),
    [renderMode, exactSize, fallbackResolution],
  );

  const overlayScale = viewportSize.width / Math.max(1, frameSize.width);

  const reserveCreditStrip = renderMode === "interactive";

  useLayoutEffect(() => {
    if (renderMode === "deterministic" && exactSize) {
      return;
    }
    const el = wrapperRef.current;
    if (!el || typeof ResizeObserver === "undefined") {
      return;
    }
    const measure = () => {
      const parent = (reserveCreditStrip ? shellRef.current : el)?.parentElement ?? null;
      const parentStyle = parent ? window.getComputedStyle(parent) : null;
      const available = parent && parentStyle
        ? {
            width: parent.clientWidth - (Number.parseFloat(parentStyle.paddingLeft) || 0) - (Number.parseFloat(parentStyle.paddingRight) || 0),
            height:
              parent.clientHeight -
              (Number.parseFloat(parentStyle.paddingTop) || 0) -
              (Number.parseFloat(parentStyle.paddingBottom) || 0) -
              (reserveCreditStrip ? creditStripPxRef.current : 0),
          }
        : null;
      if (available) setDockWidth(available.width);
      const fit = available ? fitResolutionPreset(spec.resolution, available) : null;
      setContainerFit((prev) =>
        fit && (!prev || prev.width !== fit.width || prev.height !== fit.height) ? fit : prev,
      );
      if (fit) {
        const frameStyle = window.getComputedStyle(el);
        const border = {
          width: (Number.parseFloat(frameStyle.borderLeftWidth) || 0) + (Number.parseFloat(frameStyle.borderRightWidth) || 0),
          height: (Number.parseFloat(frameStyle.borderTopWidth) || 0) + (Number.parseFloat(frameStyle.borderBottomWidth) || 0),
        };
        const interior = frameInteriorSize(fit, border);
        setObservedSize((prev) =>
          prev && prev.width === interior.width && prev.height === interior.height ? prev : interior,
        );
      } else if (el.clientWidth > 0 && el.clientHeight > 0) {
        const next = { width: el.clientWidth, height: el.clientHeight };
        setObservedSize((prev) =>
          prev && prev.width === next.width && prev.height === next.height ? prev : next,
        );
      }
    };
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    const dock = (reserveCreditStrip ? shellRef.current : el)?.parentElement;
    if (dock) {
      observer.observe(dock);
    }
    measureFitRef.current = measure;
    measure();
    return () => {
      measureFitRef.current = null;
      observer.disconnect();
    };
  }, [renderMode, exactSize, spec.resolution, reserveCreditStrip, wrapperRef, shellRef, creditStripPxRef, measureFitRef]);

  return { viewportSize, overlayScale, dockWidth, frameSize, containerFit, reserveCreditStrip };
}
