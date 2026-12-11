/** Resolves which climb callouts are active and their fade opacities. */
import { useMemo } from "react";
import { type ClimbHighlightOut, type ManifestClimb, type RenderSpecV2 } from "../../../lib/api/types";
import { smoothstep01 } from "../../../lib/geo/camera";
import { progressRatioToTimeRatio, progressToJourneyTimeS, type MatchedPhoto } from "../../../lib/geo/photos";
import { mapClimbsToTimelineProgress, type ClimbProgressMarker, type EvaluatedTimelineState, type TimelineStage } from "../../../lib/geo/timeline";

export interface UseClimbCalloutsArgs {
  climbs: readonly (ClimbHighlightOut | ManifestClimb)[];
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  durationS: number | undefined;
  isPreview: boolean;
  isCinematicStop: boolean;
  matchedPhotos: readonly MatchedPhoto[];
}

export function useClimbCallouts({ climbs, stages, spec, evaluated, durationS, isPreview, isCinematicStop, matchedPhotos }: UseClimbCalloutsArgs) {
  const mappedClimbs = useMemo(
    () => mapClimbsToTimelineProgress(climbs, stages, spec, evaluated.progressRatio),
    [climbs, stages, spec, evaluated.progressRatio],
  );

  const reachedClimbs = useMemo(() => {
    if (!spec.show_climb_callouts) return [];
    return mappedClimbs.filter(
      (c) => spec.visibility_mode === "full" || c.reached,
    );
  }, [spec.show_climb_callouts, spec.visibility_mode, mappedClimbs]);

  const { activeClimbs, climbOpacityById, climbFadingOutIds } = useMemo(() => {
    const opacities = new Map<string, number>();
    const fadingOut = new Set<string>();
    if (!spec.show_climb_callouts || reachedClimbs.length === 0) {
      return {
        activeClimbs: [] as ClimbProgressMarker[],
        climbOpacityById: opacities,
        climbFadingOutIds: fadingOut,
      };
    }
    const dur = Number.isFinite(spec.climb_callout_duration_s)
      ? spec.climb_callout_duration_s
      : 4.0;
    if (dur <= 0) {
      for (const c of reachedClimbs) {
        opacities.set(c.id, 1);
      }
      return { activeClimbs: reachedClimbs, climbOpacityById: opacities, climbFadingOutIds: fadingOut };
    }

    const totalDurationS =
      typeof durationS === "number" && Number.isFinite(durationS) && durationS > 0
        ? durationS
        : spec.duration_seconds;
    const effectivePreview = isPreview || spec.is_preview;
    const toActiveTimeS = (p: number) => {
      const clampedP = Math.min(1 - 1e-6, Math.max(1e-6, Number.isFinite(p) ? p : 0));
      if (isCinematicStop) {
        return progressToJourneyTimeS(spec, stages, clampedP, effectivePreview);
      }
      return (
        progressRatioToTimeRatio(
          matchedPhotos,
          spec,
          clampedP,
          totalDurationS,
          effectivePreview,
          stages,
        ) * totalDurationS
      );
    };

    const currentTimeS = toActiveTimeS(evaluated.progressRatio);
    const fadeIn = Math.min(0.25, dur * 0.25);
    const fadeOut = Math.min(0.45, dur * 0.35);
    const visible: ClimbProgressMarker[] = [];

    for (const climb of reachedClimbs) {
      if (!climb.reached) {
        continue;
      }
      const summitTimeS = toActiveTimeS(climb.summitProgress);
      const elapsed = currentTimeS - summitTimeS;
      if (elapsed < -1e-6 || elapsed > dur) {
        continue;
      }
      const clampedElapsed = Math.max(0, elapsed);
      let opacity = 1;
      if (fadeIn > 1e-6 && clampedElapsed < fadeIn) {
        opacity = 0.25 + 0.75 * smoothstep01(clampedElapsed / fadeIn);
      } else if (fadeOut > 1e-6 && clampedElapsed > dur - fadeOut) {
        opacity = smoothstep01((dur - clampedElapsed) / fadeOut);
        fadingOut.add(climb.id);
      }
      if (opacity > 0.01) {
        visible.push(climb);
        opacities.set(climb.id, opacity);
      }
    }
    return { activeClimbs: visible, climbOpacityById: opacities, climbFadingOutIds: fadingOut };
  }, [
    spec,
    reachedClimbs,
    durationS,
    isPreview,
    isCinematicStop,
    matchedPhotos,
    stages,
    evaluated.progressRatio,
  ]);

  return { activeClimbs, reachedClimbs, climbOpacityById, climbFadingOutIds };
}
