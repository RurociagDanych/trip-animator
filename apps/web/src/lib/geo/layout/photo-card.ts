/** Photo card placement with chapter card arbitration. */
import {
  type PhotoCardPosition,
  type PhotoCardStyle,
  type RenderSpecV2,
  resolvePhotoCardPosition,
  resolvePhotoCardScale,
} from "../../api/types";
import {
  type EvaluatedTimelineState,
} from "../timeline";
import {
  EDGE_MARGIN,
  PHOTO_CARD_EDGE_GAP,
  PHOTO_CARD_MIN_FITTED_SCALE,
  PHOTO_MARKER_CLEARANCE_PX,
} from "./constants";
import {
  estimatePhotoCardSize,
} from "./estimates";
import {
  clampRectToViewport,
  projectLngLatToScreen,
  rectIntersectionArea,
  rectsIntersect,
} from "./geometry";
import {
  pointToRectMinDistSq,
  slotToPanelPosition,
} from "./slots";
import {
  type HudPlacement,
  type Rect,
  type SolveStageLayoutInput,
  type StageLayoutSolution,
  type ViewportPadding,
} from "./types";

export interface PhotoCardContext {
  input: SolveStageLayoutInput;
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  hasActivePhoto: boolean;
  followCamera: SolveStageLayoutInput["followCamera"];
  followPadding: ViewportPadding;
  safeW: number;
  safeH: number;
  huds: StageLayoutSolution["huds"];
  placedHudRects: readonly Rect[];
  cornerObstacles: readonly Rect[];
  colorLegend: StageLayoutSolution["colorLegend"];
  chapterSlot: StageLayoutSolution["chapterCard"];
  largestOverlayScale: (base: { width: number; height: number }, requested: number) => number;
  roundScale: (scale: number) => number;
  rectsBeside: (obstacles: readonly Rect[], size: { width: number; height: number }) => Rect[];
  bottomRightTop: (gap: number) => number;
}

export interface PhotoCardResult {
  photoCard: StageLayoutSolution["photoCard"];
  chapterSlot: StageLayoutSolution["chapterCard"];
  placePhotoCard: (chapterRect: Rect | null) => NonNullable<StageLayoutSolution["photoCard"]>;
}

export function solvePhotoCard(ctx: PhotoCardContext): PhotoCardResult {
  const {
    input,
    spec,
    evaluated,
    hasActivePhoto,
    followCamera,
    followPadding,
    safeW,
    safeH,
    huds,
    placedHudRects,
    cornerObstacles,
    colorLegend: resolvedColorLegend,
    largestOverlayScale,
    roundScale,
    rectsBeside,
    bottomRightTop,
  } = ctx;
  let chapterSlot = ctx.chapterSlot;

  const photoStyle: PhotoCardStyle = spec.photo_card_style ?? "corner";
  const photoPosition: PhotoCardPosition = resolvePhotoCardPosition(spec.photo_card_position);
  const requestedPhotoScale = resolvePhotoCardScale(spec.photo_card_scale);
  const photoCardScale = largestOverlayScale(
    estimatePhotoCardSize(safeW, safeH, photoStyle, 1, 1),
    requestedPhotoScale,
  );
  const topHudRects = huds
    .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === "top")
    .map((hud) => hud.rect);
  const bottomHudRects = huds
    .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === "bottom")
    .map((hud) => hud.rect);
  const topFloor = Math.max(
    EDGE_MARGIN,
    ...topHudRects.map((rect) => rect.y + rect.height + PHOTO_CARD_EDGE_GAP),
  );
  const bottomCeil = Math.min(
    safeH - EDGE_MARGIN,
    ...bottomHudRects.map((rect) => rect.y - PHOTO_CARD_EDGE_GAP),
  );
  const markerClearanceSq = PHOTO_MARKER_CLEARANCE_PX * PHOTO_MARKER_CLEARANCE_PX;

  const placePhotoCard = (chapterRect: Rect | null): NonNullable<StageLayoutSolution["photoCard"]> => {
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    if (chapterRect) obstacles.push(chapterRect);
    obstacles.push(...cornerObstacles);

    const nonHudObstacles: Rect[] = [];
    if (resolvedColorLegend) nonHudObstacles.push(resolvedColorLegend.rect);
    if (chapterRect) nonHudObstacles.push(chapterRect);
    nonHudObstacles.push(...cornerObstacles);

    const hardObstacles: Rect[] = [...placedHudRects, ...cornerObstacles];
    const softObstacles: Rect[] = [];
    if (resolvedColorLegend) softObstacles.push(resolvedColorLegend.rect);
    if (chapterRect) softObstacles.push(chapterRect);

    let photoMarkerScreen: { x: number; y: number } | null = null;
    if (followCamera) {
      const scr = projectLngLatToScreen(
        evaluated.markerPosition,
        followCamera.center,
        followCamera.zoom,
        followCamera.pitch,
        followCamera.bearing,
        safeW,
        safeH,
        followPadding,
        followCamera.opticalScale,
      );
      if (scr.visible) {
        photoMarkerScreen = { x: scr.x, y: scr.y };
      }
    } else if (
      input.markerScreen &&
      Number.isFinite(input.markerScreen.x) &&
      Number.isFinite(input.markerScreen.y)
    ) {
      photoMarkerScreen = { x: input.markerScreen.x, y: input.markerScreen.y };
    }

    const markerHits = (rect: Rect): boolean =>
      photoMarkerScreen !== null &&
      pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, rect) < markerClearanceSq;

    type PhotoCandidate = {
      corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
      rect: Rect;
    };
    type ExplicitPhotoPosition = Exclude<PhotoCardPosition, "auto">;
    const cornerCandidates = (card: { width: number; height: number }): PhotoCandidate[] => [
      {
        corner: "top-right",
        rect: {
          x: safeW - EDGE_MARGIN - card.width,
          y: EDGE_MARGIN,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "bottom-right",
        rect: {
          x: safeW - EDGE_MARGIN - card.width,
          y: bottomRightTop(12) - card.height,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "top-left",
        rect: {
          x: EDGE_MARGIN,
          y: EDGE_MARGIN,
          width: card.width,
          height: card.height,
        },
      },
      {
        corner: "bottom-left",
        rect: {
          x: EDGE_MARGIN,
          y: safeH - EDGE_MARGIN - card.height,
          width: card.width,
          height: card.height,
        },
      },
    ];
    const cornerLabel = (rect: Rect): PhotoCandidate["corner"] => {
      const vertical = rect.y + rect.height / 2 < safeH / 2 ? "top" : "bottom";
      const horizontal = rect.x + rect.width / 2 < safeW / 2 ? "left" : "right";
      return `${vertical}-${horizontal}`;
    };
    const hudRelativeCandidates = (card: { width: number; height: number }): PhotoCandidate[] => {
      const rects: Rect[] = [];
      const rightX = safeW - EDGE_MARGIN - card.width;
      for (const hudRect of placedHudRects) {
        const belowY = hudRect.y + hudRect.height + 12;
        const aboveY = hudRect.y - 12 - card.height;
        for (const y of [belowY, aboveY]) {
          rects.push({ x: rightX, y, width: card.width, height: card.height });
          rects.push({ x: EDGE_MARGIN, y, width: card.width, height: card.height });
        }
      }
      const middleY = Math.round((safeH - card.height) / 2);
      rects.push({ x: rightX, y: middleY, width: card.width, height: card.height });
      rects.push({ x: EDGE_MARGIN, y: middleY, width: card.width, height: card.height });
      return rects.map((rect) => {
        const clamped = clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN);
        return { corner: cornerLabel(clamped), rect: clamped };
      });
    };
    const hitsHud = (rect: Rect): boolean =>
      placedHudRects.some((hudRect) => rectsIntersect(rect, hudRect, 10));
    const scoreCandidates = (
      candidates: PhotoCandidate[],
      against: readonly Rect[] = obstacles,
    ): { candidate: PhotoCandidate; score: number } => {
      let best = { candidate: candidates[0]!, score: Infinity };
      for (let i = 0; i < candidates.length; i++) {
        const cand = candidates[i]!;
        const clamped = clampRectToViewport(cand.rect, safeW, safeH, EDGE_MARGIN);
        let score = i * 5;
        for (const obs of against) {
          if (rectsIntersect(clamped, obs, 10)) {
            score += 2000 + rectIntersectionArea(clamped, obs);
          }
        }
        if (photoMarkerScreen) {
          const dSq = pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, clamped);
          if (dSq < 2500) {
            score += 500 - Math.sqrt(dSq) * 5;
          }
        }
        if (score < best.score) {
          best = { candidate: { corner: cand.corner, rect: clamped }, score };
        }
      }
      return best;
    };

    const resolveExplicit = (
      preferred: ExplicitPhotoPosition,
    ): { placement: NonNullable<StageLayoutSolution["photoCard"]>; valid: boolean } => {
      const [prefEdge, prefHoriz] = preferred.split("-") as ["top" | "bottom", "left" | "center" | "right"];
      const oppositeEdge: "top" | "bottom" = prefEdge === "top" ? "bottom" : "top";

      const scaleLadder: number[] = [];
      for (const mult of [1, 0.85, 0.7, 0.55]) {
        const candScale = Math.max(PHOTO_CARD_MIN_FITTED_SCALE, roundScale(photoCardScale * mult));
        if (!scaleLadder.includes(candScale)) {
          scaleLadder.push(candScale);
        }
      }

      const preferredXFor = (width: number): number => {
        const maxX = Math.max(EDGE_MARGIN, safeW - EDGE_MARGIN - width);
        if (prefHoriz === "left") return EDGE_MARGIN;
        if (prefHoriz === "center") return Math.max(EDGE_MARGIN, Math.min(maxX, Math.round((safeW - width) / 2)));
        return maxX;
      };

      const resolveYFor = (edge: "top" | "bottom", x: number, width: number, height: number): number => {
        const xOverlapping = nonHudObstacles.filter(
          (obs) =>
            obs.x < x + width + PHOTO_CARD_EDGE_GAP &&
            x < obs.x + obs.width + PHOTO_CARD_EDGE_GAP,
        );
        if (edge === "top") {
          const topObs = xOverlapping.filter((obs) => obs.y + obs.height / 2 < safeH / 2);
          return Math.max(
            topFloor,
            ...topObs.map((obs) => obs.y + obs.height + PHOTO_CARD_EDGE_GAP),
          );
        }
        const bottomObs = xOverlapping.filter((obs) => obs.y + obs.height / 2 >= safeH / 2);
        return (
          Math.min(
            bottomCeil,
            ...bottomObs.map((obs) => obs.y - PHOTO_CARD_EDGE_GAP),
          ) - height
        );
      };

      const isValidRect = (rect: Rect): boolean => {
        if (
          rect.x < EDGE_MARGIN ||
          rect.y < EDGE_MARGIN ||
          rect.x + rect.width > safeW - EDGE_MARGIN ||
          rect.y + rect.height > safeH - EDGE_MARGIN
        ) {
          return false;
        }
        if (rect.y < topFloor || rect.y + rect.height > bottomCeil) {
          return false;
        }
        if (obstacles.some((obs) => rectsIntersect(rect, obs, 10))) {
          return false;
        }
        if (markerHits(rect)) {
          return false;
        }
        return true;
      };

      const generated: Array<{ rect: Rect; scale: number }> = [];

      for (const edge of [prefEdge, oppositeEdge]) {
        for (const candScale of scaleLadder) {
          const card = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, candScale);
          const maxX = Math.max(EDGE_MARGIN, safeW - EDGE_MARGIN - card.width);
          const clampX = (rawX: number): number => Math.max(EDGE_MARGIN, Math.min(maxX, Math.round(rawX)));
          const prefX = preferredXFor(card.width);
          const rowY = edge === "top" ? topFloor : bottomCeil - card.height;

          const xSet = new Set<number>([
            clampX(EDGE_MARGIN),
            clampX(Math.round((safeW - card.width) / 2)),
            clampX(safeW - EDGE_MARGIN - card.width),
          ]);
          for (const obs of obstacles) {
            if (
              obs.y < rowY + card.height + PHOTO_CARD_EDGE_GAP &&
              rowY < obs.y + obs.height + PHOTO_CARD_EDGE_GAP
            ) {
              xSet.add(clampX(obs.x + obs.width + PHOTO_CARD_EDGE_GAP));
              xSet.add(clampX(obs.x - PHOTO_CARD_EDGE_GAP - card.width));
            }
          }
          if (photoMarkerScreen) {
            xSet.add(clampX(photoMarkerScreen.x + PHOTO_MARKER_CLEARANCE_PX));
            xSet.add(clampX(photoMarkerScreen.x - PHOTO_MARKER_CLEARANCE_PX - card.width));
          }

          const candidates = Array.from(xSet).map((x) => {
            const y = resolveYFor(edge, x, card.width, card.height);
            const rect: Rect = { x, y, width: card.width, height: card.height };
            const markerDistSq = photoMarkerScreen
              ? pointToRectMinDistSq(photoMarkerScreen.x, photoMarkerScreen.y, rect)
              : 0;
            return { x, rect, markerDistSq };
          });

          candidates.sort((a, b) => {
            const dPref = Math.abs(a.x - prefX) - Math.abs(b.x - prefX);
            if (dPref !== 0) return dPref;
            if (b.markerDistSq !== a.markerDistSq) return b.markerDistSq - a.markerDistSq;
            return a.x - b.x;
          });

          for (const cand of candidates) {
            generated.push({ rect: cand.rect, scale: candScale });
            if (isValidRect(cand.rect)) {
              return {
                placement: {
                  corner: cornerLabel(cand.rect),
                  rect: cand.rect,
                  style: photoStyle,
                  scale: candScale,
                },
                valid: true,
              };
            }
          }
        }
      }

      const nominalCard = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, photoCardScale);
      const nominalX = preferredXFor(nominalCard.width);
      const nominalY = resolveYFor(prefEdge, nominalX, nominalCard.width, nominalCard.height);
      const nominalCenterX = nominalX + nominalCard.width / 2;
      const nominalCenterY = nominalY + nominalCard.height / 2;
      const centerDistSq = (rect: Rect): number => {
        const dx = rect.x + rect.width / 2 - nominalCenterX;
        const dy = rect.y + rect.height / 2 - nominalCenterY;
        return dx * dx + dy * dy;
      };

      for (const candScale of scaleLadder) {
        const card = estimatePhotoCardSize(safeW, safeH, photoStyle, 1, candScale);
        const beside = rectsBeside(obstacles, card);
        let bestBeside: { rect: Rect; distSq: number } | null = null;
        for (const rect of beside) {
          generated.push({ rect, scale: candScale });
          if (!isValidRect(rect)) continue;
          const distSq = centerDistSq(rect);
          if (!bestBeside || distSq < bestBeside.distSq) {
            bestBeside = { rect, distSq };
          }
        }
        if (bestBeside) {
          return {
            placement: {
              corner: cornerLabel(bestBeside.rect),
              rect: bestBeside.rect,
              style: photoStyle,
              scale: candScale,
            },
            valid: true,
          };
        }
      }

      let bestFallback: {
        rect: Rect;
        scale: number;
        hardArea: number;
        markerHit: number;
        softArea: number;
        distSq: number;
      } | null = null;

      for (const entry of generated) {
        const clamped = clampRectToViewport(entry.rect, safeW, safeH, EDGE_MARGIN);
        let hardArea = 0;
        for (const obs of hardObstacles) {
          hardArea += rectIntersectionArea(clamped, obs);
        }
        const markerHit = markerHits(clamped) ? 1 : 0;
        let softArea = 0;
        for (const obs of softObstacles) {
          softArea += rectIntersectionArea(clamped, obs);
        }
        const distSq = centerDistSq(clamped);
        if (
          !bestFallback ||
          hardArea < bestFallback.hardArea ||
          (hardArea === bestFallback.hardArea &&
            (markerHit < bestFallback.markerHit ||
              (markerHit === bestFallback.markerHit &&
                (softArea < bestFallback.softArea ||
                  (softArea === bestFallback.softArea && distSq < bestFallback.distSq)))))
        ) {
          bestFallback = {
            rect: clamped,
            scale: entry.scale,
            hardArea,
            markerHit,
            softArea,
            distSq,
          };
        }
      }

      const fallbackRect =
        bestFallback?.rect ??
        clampRectToViewport(
          { x: nominalX, y: nominalY, width: nominalCard.width, height: nominalCard.height },
          safeW,
          safeH,
          EDGE_MARGIN,
        );
      const fallbackScale = bestFallback?.scale ?? photoCardScale;
      return {
        placement: {
          corner: cornerLabel(fallbackRect),
          rect: fallbackRect,
          style: photoStyle,
          scale: fallbackScale,
        },
        valid: false,
      };
    };

    if (photoPosition !== "auto") {
      return resolveExplicit(photoPosition).placement;
    }

    const placePhoto = (against: readonly Rect[]): { candidate: PhotoCandidate; score: number } => {
      let best = scoreCandidates(
        cornerCandidates(estimatePhotoCardSize(safeW, safeH, photoStyle, 1, photoCardScale)),
        against,
      );
      if (placedHudRects.length > 1 && hitsHud(best.candidate.rect)) {
        for (const shrink of [1, 0.85, 0.7]) {
          const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink, photoCardScale);
          const attempt = scoreCandidates([...cornerCandidates(card), ...hudRelativeCandidates(card)], against);
          if (attempt.score < best.score) best = attempt;
          if (!hitsHud(best.candidate.rect)) break;
        }
      }
      return best;
    };

    let best = placePhoto(obstacles);
    const hitsFixed = (rect: Rect): boolean => obstacles.some((obstacle) => rectsIntersect(rect, obstacle));
    if (hitsFixed(best.candidate.rect)) {
      for (const shrink of [1, 0.85, 0.7]) {
        const card = estimatePhotoCardSize(safeW, safeH, photoStyle, shrink, photoCardScale);
        const free = rectsBeside(obstacles, card)
          .map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN))
          .filter((rect) => !hitsFixed(rect))
          .map((rect) => ({ corner: cornerLabel(rect), rect }));
        if (free.length > 0) {
          best = scoreCandidates(free);
          break;
        }
      }
    }

    if (
      (photoCardScale !== 1 && (hitsFixed(best.candidate.rect) || markerHits(best.candidate.rect))) ||
      (input.markerScreen != null && markerHits(best.candidate.rect))
    ) {
      const escalated = resolveExplicit(best.candidate.corner);
      if (escalated.valid) {
        return escalated.placement;
      }
    }

    return { ...best.candidate, style: photoStyle, scale: photoCardScale };
  };
  let resolvedPhotoCard: StageLayoutSolution["photoCard"] = null;
  if (hasActivePhoto) {
    resolvedPhotoCard = placePhotoCard(chapterSlot?.rect ?? null);
    if (chapterSlot) {
      const photoRect = resolvedPhotoCard.rect;
      const hitsFixed = (rect: Rect): boolean =>
        [...placedHudRects, ...(resolvedColorLegend ? [resolvedColorLegend.rect] : []), ...cornerObstacles].some(
          (obstacle) => rectsIntersect(rect, obstacle),
        );
      let withoutChapter: ReturnType<typeof placePhotoCard> | null = null;
      let hideChapter = rectsIntersect(photoRect, chapterSlot.rect);
      if (!hideChapter && hitsFixed(photoRect)) {
        withoutChapter = placePhotoCard(null);
        hideChapter = !hitsFixed(withoutChapter.rect);
      }
      if (hideChapter) {
        chapterSlot = null;
        resolvedPhotoCard = withoutChapter ?? placePhotoCard(null);
      }
    }
  }

  return { photoCard: resolvedPhotoCard, chapterSlot, placePhotoCard };
}
