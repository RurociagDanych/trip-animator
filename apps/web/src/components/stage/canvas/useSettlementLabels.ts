/** Owns the uniform settlement label controller for the map. */
import { type RefObject, useLayoutEffect } from "react";
import type maplibregl from "maplibre-gl";
import { createSettlementLabelController, type SettlementLabelController } from "../../../lib/geo/settlement-labels";
import { type TimelineStage } from "../../../lib/geo/timeline";

export interface UseSettlementLabelsArgs {
  mapRef: RefObject<maplibregl.Map | null>;
  needsUniformLabels: boolean;
  settlementControllerRef: RefObject<SettlementLabelController | null>;
  settlementDetailZoom: number;
  settlementLayersChangedRef: RefObject<boolean>;
  stages: readonly TimelineStage[];
  webglAvailable: boolean;
  renderMode: "interactive" | "deterministic";
  uniformLabels: boolean;
}

export function useSettlementLabels({ mapRef, needsUniformLabels, settlementControllerRef, settlementDetailZoom, settlementLayersChangedRef, stages, webglAvailable, renderMode, uniformLabels }: UseSettlementLabelsArgs) {
  useLayoutEffect(() => {
    const map = mapRef.current;
    if (!map || !needsUniformLabels) {
      settlementControllerRef.current = null;
      return;
    }
    const controller = createSettlementLabelController({
      map,
      stages,
      detailZoom: settlementDetailZoom,
      onLayersChanged: () => {
        settlementLayersChangedRef.current = true;
      },
    });
    settlementControllerRef.current = controller;
    const onStyleLoad = () => {
      controller.handleStyleLoad();
    };
    const onMoveEnd = () => {
      void controller.syncViewport();
    };
    map.on("style.load", onStyleLoad);
    map.on("moveend", onMoveEnd);
    return () => {
      map.off("style.load", onStyleLoad);
      map.off("moveend", onMoveEnd);
      if (settlementControllerRef.current === controller) {
        settlementControllerRef.current = null;
      }
      // Identity check against the latest map: a replaced map was already torn down by its own cleanup.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      if (mapRef.current === map) {
        controller.dispose();
      }
    };
  }, [stages, webglAvailable, renderMode, needsUniformLabels, settlementDetailZoom, mapRef, settlementControllerRef, settlementLayersChangedRef]);

  useLayoutEffect(() => {
    settlementControllerRef.current?.setEnabled(uniformLabels);
  }, [uniformLabels, stages, webglAvailable, renderMode, needsUniformLabels, settlementDetailZoom, settlementControllerRef]);

}
