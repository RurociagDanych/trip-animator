/** Finale poster placement against already placed overlays. */
import {
  type RenderSpecV2,
} from "../../api/types";
import {
  type EvaluatedTimelineState,
} from "../timeline";
import {
  EDGE_MARGIN,
} from "./constants";
import {
  estimateFinalePosterSize,
} from "./estimates";
import {
  clampRectToViewport,
  rectIntersectionArea,
  rectsIntersect,
} from "./geometry";
import {
  type Rect,
  type SolveStageLayoutInput,
  type StageLayoutSolution,
} from "./types";
import {
  type PhotoCardResult,
} from "./photo-card";

export interface FinalePosterContext {
  input: SolveStageLayoutInput;
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  safeW: number;
  safeH: number;
  placedHudRects: readonly Rect[];
  cornerObstacles: readonly Rect[];
  colorLegend: StageLayoutSolution["colorLegend"];
  chapterSlot: StageLayoutSolution["chapterCard"];
  chapterCard: StageLayoutSolution["chapterCard"];
  photoCard: StageLayoutSolution["photoCard"];
  placePhotoCard: PhotoCardResult["placePhotoCard"];
  rectsBeside: (obstacles: readonly Rect[], size: { width: number; height: number }) => Rect[];
}

export interface FinalePosterResult {
  finalePoster: StageLayoutSolution["finalePoster"];
  chapterCard: StageLayoutSolution["chapterCard"];
  photoCard: StageLayoutSolution["photoCard"];
}

export function solveFinalePoster(ctx: FinalePosterContext): FinalePosterResult {
  const {
    input,
    spec,
    evaluated,
    safeW,
    safeH,
    placedHudRects,
    cornerObstacles,
    colorLegend: resolvedColorLegend,
    chapterSlot,
    placePhotoCard,
    rectsBeside,
  } = ctx;
  let resolvedChapterCard = ctx.chapterCard;
  let resolvedPhotoCard = ctx.photoCard;

  const activeFinale =
    input.hasActiveFinalePoster ?? (spec.show_finale_poster && evaluated.progressRatio >= 0.999);
  const solvePoster = (): StageLayoutSolution["finalePoster"] => {
    if (activeFinale) {
      const fpSize = estimateFinalePosterSize(safeW, safeH);
      const obstacles: Rect[] = [];
      obstacles.push(...placedHudRects);
      if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
      if (resolvedPhotoCard) obstacles.push(resolvedPhotoCard.rect);
      if (resolvedChapterCard) obstacles.push(resolvedChapterCard.rect);
      obstacles.push(...cornerObstacles);

      const cx = Math.round((safeW - fpSize.width) / 2);
      const cy = Math.round((safeH - fpSize.height) / 2);
      const posterCandidates: Rect[] = [
        { x: cx, y: cy, width: fpSize.width, height: fpSize.height },
        {
          x: cx,
          y: Math.max(EDGE_MARGIN, cy - 60),
          width: fpSize.width,
          height: fpSize.height,
        },
        {
          x: cx,
          y: Math.min(safeH - EDGE_MARGIN - fpSize.height, cy + 60),
          width: fpSize.width,
          height: fpSize.height,
        },
        ...(placedHudRects.length > 0 ? placedHudRects : [null]).map((hudRect) => ({
          x: Math.max(EDGE_MARGIN, hudRect ? hudRect.x + hudRect.width + 12 : cx),
          y: cy,
          width: fpSize.width,
          height: fpSize.height,
        })),
      ];

      const bestPoster = (candidates: readonly Rect[], against: readonly Rect[]): Rect => {
        let bestPosterRect = clampRectToViewport(candidates[0]!, safeW, safeH, EDGE_MARGIN);
        let bestPosterScore = Infinity;
        for (let i = 0; i < candidates.length; i++) {
          const clamped = clampRectToViewport(candidates[i]!, safeW, safeH, EDGE_MARGIN);
          let score = i * 5;
          for (const obs of against) {
            if (rectsIntersect(clamped, obs, 8)) {
              score += 2000 + rectIntersectionArea(clamped, obs);
            }
          }
          if (score < bestPosterScore) {
            bestPosterScore = score;
            bestPosterRect = clamped;
          }
        }
        return bestPosterRect;
      };
      const hitsAny = (rect: Rect, against: readonly Rect[]): boolean =>
        against.some((obstacle) => rectsIntersect(rect, obstacle));

      let posterRect = bestPoster(posterCandidates, obstacles);
      if (hitsAny(posterRect, obstacles)) {
        const wider = [
          ...posterCandidates,
          { x: cx, y: EDGE_MARGIN, width: fpSize.width, height: fpSize.height },
          { x: cx, y: safeH - EDGE_MARGIN - fpSize.height, width: fpSize.width, height: fpSize.height },
          ...rectsBeside(obstacles, fpSize),
        ].map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN));
        const free = wider.filter((rect) => !hitsAny(rect, obstacles));
        if (free.length > 0) {
          posterRect = bestPoster(free, obstacles);
        } else {
          const fixedObstacles = obstacles.filter((obstacle) => obstacle !== resolvedChapterCard?.rect);
          const clearOfFixed = wider.filter((rect) => !hitsAny(rect, fixedObstacles));
          const clearOfWatermark = wider.filter((rect) => !cornerObstacles.some((corner) => rectsIntersect(rect, corner)));
          posterRect = bestPoster(
            clearOfFixed.length > 0 ? clearOfFixed : clearOfWatermark.length > 0 ? clearOfWatermark : wider,
            fixedObstacles,
          );
          if (resolvedChapterCard && rectsIntersect(posterRect, resolvedChapterCard.rect)) resolvedChapterCard = null;
        }
      }
      return { rect: posterRect };
    }
    return null;
  };
  let resolvedFinalePoster = solvePoster();
  if (
    chapterSlot &&
    !resolvedChapterCard &&
    resolvedPhotoCard &&
    resolvedFinalePoster &&
    rectsIntersect(resolvedFinalePoster.rect, resolvedPhotoCard.rect)
  ) {
    resolvedPhotoCard = placePhotoCard(null);
    resolvedFinalePoster = solvePoster();
  }

  return { finalePoster: resolvedFinalePoster, chapterCard: resolvedChapterCard, photoCard: resolvedPhotoCard };
}
