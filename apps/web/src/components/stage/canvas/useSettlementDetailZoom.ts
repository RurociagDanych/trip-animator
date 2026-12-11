/** Picks the settlement label detail zoom for the current stages and camera mode. */
import { useMemo } from "react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { pickSettlementDetailZoom } from "../../../lib/geo/settlement-labels";
import { computeAdaptiveFollowCamera, type TimelineStage } from "../../../lib/geo/timeline";

export interface UseSettlementDetailZoomArgs {
  needsUniformLabels: boolean;
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  viewportSize: { width: number; height: number; };
  journeyDurationS: number | undefined;
  travelDurationS: number | undefined;
  isPreview: boolean;
}

export function useSettlementDetailZoom({ needsUniformLabels, stages, spec, viewportSize, journeyDurationS, travelDurationS, isPreview }: UseSettlementDetailZoomArgs) {
  const settlementDetailZoom = useMemo(() => {
    if (!needsUniformLabels || stages.length === 0) {
      return pickSettlementDetailZoom();
    }
    if (spec.camera_mode === "follow-marker") {
      const zooms = [0.1, 0.3, 0.5, 0.7, 0.9]
        .map(
          (p) =>
            computeAdaptiveFollowCamera(stages, spec, p, {
              viewportWidth: viewportSize.width,
              viewportHeight: viewportSize.height,
              durationS: journeyDurationS,
              travelDurationS,
              isPreview,
            }).baseZoom,
        )
        .filter(Number.isFinite)
        .sort((a, b) => a - b);
      const medianZoom = zooms[Math.floor(zooms.length / 2)];
      return pickSettlementDetailZoom(medianZoom);
    }
    let minLon = Infinity;
    let maxLon = -Infinity;
    let minLat = Infinity;
    let maxLat = -Infinity;
    for (const stage of stages) {
      for (const point of stage.points) {
        if (!Number.isFinite(point.lon) || !Number.isFinite(point.lat)) continue;
        if (point.lon < minLon) minLon = point.lon;
        if (point.lon > maxLon) maxLon = point.lon;
        if (point.lat < minLat) minLat = point.lat;
        if (point.lat > maxLat) maxLat = point.lat;
      }
    }
    if (!Number.isFinite(minLon)) {
      return pickSettlementDetailZoom();
    }
    const maxSpan = Math.max(maxLon - minLon, maxLat - minLat, 0.005);
    return pickSettlementDetailZoom(Math.log2(360 / maxSpan) - 1);
  }, [
    needsUniformLabels,
    stages,
    spec,
    viewportSize.width,
    viewportSize.height,
    journeyDurationS,
    travelDurationS,
    isPreview,
  ]);

  return { settlementDetailZoom };
}
