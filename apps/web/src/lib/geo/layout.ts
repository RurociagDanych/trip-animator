import {
  solveClimbCallouts,
} from "./layout/climb-callouts";
import {
  EDGE_MARGIN,
  MAP_CREDIT_GAP,
  WATERMARK_MARGIN_BOTTOM,
  WATERMARK_MARGIN_RIGHT,
} from "./layout/constants";
import {
  MIN_CHAPTER_CARD_SCALE,
  MIN_FITTED_OVERLAY_SCALE,
  estimateChapterCardSize,
  estimateColorLegendSize,
  estimateMapCreditRect,
  estimateStatisticsHudSize,
  estimateWatermarkSize,
  hudFrameScaleFactor,
  hudShrinkCaps,
  panelDrawsElevationChart,
  scaleOverlaySize,
} from "./layout/estimates";
import {
  solveFinalePoster,
} from "./layout/finale-poster";
import {
  clampRectToViewport,
  firstDrawnStatisticsPanelIndex,
  projectLngLatToScreen,
  rectIntersectionArea,
  rectsIntersect,
} from "./layout/geometry";
import {
  solvePhotoCard,
} from "./layout/photo-card";
import {
  clampViewportPadding,
  getSlotOrderForPreferred,
  placeWatermark,
  positionToNominalSlot,
  slotToPanelPosition,
  slotToRect,
} from "./layout/slots";
import {
  type HudPlacement,
  type HudSlotId,
  type Rect,
  type SolveStageLayoutInput,
  type StageLayoutSolution,
  type ViewportPadding,
} from "./layout/types";

export type {
  ClimbCalloutSlot,
  ClimbCalloutTarget,
  HudPlacement,
  HudRowCount,
  HudSlotId,
  Rect,
  ScreenProjection,
  SolveStageLayoutInput,
  StageLayoutSolution,
  ViewportPadding,
} from "./layout/types";
export {
  clampRectToViewport,
  firstDrawnStatisticsPanelIndex,
  leaderEndpointForRect,
  projectLngLatToScreen,
  rectIntersectionArea,
  rectsIntersect,
} from "./layout/geometry";
export {
  ELEVATION_CHART_HEIGHT_PX,
  ELEVATION_CHART_WIDTH_PX,
  MIN_CHAPTER_CARD_SCALE,
  NARROW_FRAME_HUD_SCALE,
  WEATHER_CAPTION_HEIGHT_PX,
  WEATHER_CAPTION_MIN_WIDTH_PX,
  creditStripRows,
  elevationChartBoxSize,
  estimateActivityChipWidth,
  estimateChapterCardSize,
  estimateColorLegendSize,
  estimateFinalePosterSize,
  estimateMapCreditRect,
  estimateMetricCellWidth,
  estimatePhotoCardSize,
  estimateStatisticsHudSize,
  estimateWatermarkSize,
  estimateWeatherMetricWidth,
  hudFrameScaleFactor,
  hudShrinkCaps,
  panelDrawsElevationChart,
  scaleOverlaySize,
  scaleViewportPadding,
  splitMetricsIntoTwoRows,
  weatherCaptionFontPx,
  weatherCaptionHeightUnscaledPx,
  weatherCaptionMinWidthUnscaledPx,
  weatherCaptionUnit,
} from "./layout/estimates";
export {
  clampFitTrackPadding,
} from "./layout/slots";

export function solveStageLayout(input: SolveStageLayoutInput): StageLayoutSolution {
  const {
    stages,
    spec,
    evaluated,
    viewportW,
    viewportH,
    isPreview,
    hasActivePhoto,
    followCamera,
  } = input;

  const safeW = Math.max(240, Math.round(viewportW));
  const safeH = Math.max(240, Math.round(viewportH));
  const gutter = 20;

  const wmSize = estimateWatermarkSize(isPreview || spec.is_preview);
  const defaultWatermarkRect: Rect | null = wmSize
    ? clampRectToViewport(
        {
          x: safeW - WATERMARK_MARGIN_RIGHT - wmSize.width,
          y: safeH - WATERMARK_MARGIN_BOTTOM - wmSize.height,
          width: wmSize.width,
          height: wmSize.height,
        },
        safeW,
        safeH,
        0,
      )
    : null;
  const cornerReserve = defaultWatermarkRect;
  const mapCreditRect = input.mapCredits ? estimateMapCreditRect(input.mapCredits, safeW, safeH) : null;
  const liftClearOfCredit = (rect: Rect): Rect =>
    mapCreditRect && rectsIntersect(rect, mapCreditRect, MAP_CREDIT_GAP)
      ? { ...rect, y: mapCreditRect.y - MAP_CREDIT_GAP - rect.height }
      : rect;

  const chipPanelIndex = firstDrawnStatisticsPanelIndex(spec.statistics_panels);
  const hasActivityChip = evaluated.activeStage !== null;
  const panelPlans = spec.statistics_panels.map((panel, index) => {
    if (!panel.enabled || panel.metrics.length === 0) return null;
    const size = estimateStatisticsHudSize(
      panel,
      hasActivityChip && index === chipPanelIndex,
      safeW,
      safeH,
    );
    const slot = positionToNominalSlot(panel.position);
    return {
      panel,
      size,
      slot,
      rect: liftClearOfCredit(slotToRect(slot, size.width, size.height, safeW, safeH)),
    };
  });

  const basePad = 48;
  const frameFactor = hudFrameScaleFactor(safeW, safeH);
  const roundScale = (scale: number): number => Math.round(scale * 100) / 100;
  const largestOverlayScale = (base: { width: number; height: number }, requested: number): number =>
    Math.max(
      MIN_FITTED_OVERLAY_SCALE,
      Math.min(
        roundScale(requested),
        Math.floor(
          Math.min((safeW - EDGE_MARGIN * 2) / base.width, (safeH - EDGE_MARGIN * 2) / base.height) * 100,
        ) / 100,
      ),
    );

  const rawSafePad: ViewportPadding = {
    top: basePad,
    bottom: basePad,
    left: basePad,
    right: basePad,
  };

  for (const plan of panelPlans) {
    if (!plan) continue;
    const { slot, rect } = plan;
    if (slot.startsWith("top")) {
      rawSafePad.top = Math.max(rawSafePad.top, rect.y + rect.height + gutter);
    } else if (slot.startsWith("bottom")) {
      rawSafePad.bottom = Math.max(rawSafePad.bottom, safeH - rect.y + gutter);
    } else if (slot.startsWith("left")) {
      rawSafePad.left = Math.max(rawSafePad.left, rect.x + rect.width + gutter);
    } else if (slot.startsWith("right")) {
      rawSafePad.right = Math.max(rawSafePad.right, safeW - rect.x + gutter);
    }
  }
  const fitPadding = clampViewportPadding(rawSafePad, safeW, safeH);

  let followPadding: ViewportPadding = { ...fitPadding };
  if (spec.camera_mode === "follow-marker" && followCamera) {
    const lookaheadOffsetMax = Math.round(Math.min(safeW, safeH) * 0.14);
    const pCur = projectLngLatToScreen(
      evaluated.markerPosition,
      followCamera.center,
      followCamera.zoom,
      followCamera.pitch,
      followCamera.bearing,
      safeW,
      safeH,
      fitPadding,
      followCamera.opticalScale,
    );
    const pPrev = projectLngLatToScreen(
      evaluated.previousPosition,
      followCamera.center,
      followCamera.zoom,
      followCamera.pitch,
      followCamera.bearing,
      safeW,
      safeH,
      fitPadding,
      followCamera.opticalScale,
    );
    const dx = pCur.x - pPrev.x;
    const dy = pCur.y - pPrev.y;
    const len = Math.hypot(dx, dy);
    if (len > 1) {
      const ux = dx / len;
      const uy = dy / len;
      const shift = Math.min(lookaheadOffsetMax, Math.round(len * 0.4));
      followPadding = clampViewportPadding(
        {
          top: fitPadding.top + (uy < -0.25 ? Math.round(-uy * shift) : 0),
          bottom: fitPadding.bottom + (uy > 0.25 ? Math.round(uy * shift) : 0),
          left: fitPadding.left + (ux < -0.25 ? Math.round(-ux * shift) : 0),
          right: fitPadding.right + (ux > 0.25 ? Math.round(ux * shift) : 0),
        },
        safeW,
        safeH,
      );
    }
  }

  const markerScreen =
    spec.camera_mode === "follow-marker" &&
    followCamera &&
    stages.some((s) => s.points.length > 0)
      ? projectLngLatToScreen(
          evaluated.markerPosition,
          followCamera.center,
          followCamera.zoom,
          followCamera.pitch,
          followCamera.bearing,
          safeW,
          safeH,
          followPadding,
          followCamera.opticalScale,
        )
      : null;
  const markerMargin = 16;
  const markerHitsRect = (rect: Rect): boolean =>
    markerScreen !== null &&
    markerScreen.visible &&
    markerScreen.x >= rect.x - markerMargin &&
    markerScreen.x <= rect.x + rect.width + markerMargin &&
    markerScreen.y >= rect.y - markerMargin &&
    markerScreen.y <= rect.y + rect.height + markerMargin;

  const huds: StageLayoutSolution["huds"] = [];
  const placedHudRects: Rect[] = [];
  for (let planIndex = 0; planIndex < panelPlans.length; planIndex++) {
    const plan = panelPlans[planIndex];
    if (!plan) {
      huds.push(null);
      continue;
    }
    const { panel, size, slot: nominalSlot, rect: nominalRect } = plan;
    const laterNominalRects = panelPlans
      .slice(planIndex + 1)
      .filter((later): later is NonNullable<typeof later> => later !== null)
      .map((later) => later.rect);
    const hitsPlaced = (rect: Rect): boolean =>
      placedHudRects.some((placed) => rectsIntersect(rect, placed, 8));
    const markerBlocks = (rect: Rect): boolean => panel.collision_avoidance && markerHitsRect(rect);

    let resolved: HudPlacement = { rect: nominalRect, slot: nominalSlot, scale: size.scale, rows: size.rows };
    if (markerBlocks(nominalRect) || hitsPlaced(nominalRect)) {
      const candidateSlots = getSlotOrderForPreferred(nominalSlot).filter(
        (slot) => !panelDrawsElevationChart(panel) || ["top", "bottom"].includes(slotToPanelPosition(slot)),
      );
      const scanSlots = (maxScale: number) => {
        const slotDimensions = (slot: HudSlotId) => {
          const panelPos = slotToPanelPosition(slot);
          if (panelPos === panel.position && maxScale === Infinity) {
            return size;
          }
          return estimateStatisticsHudSize(
            { ...panel, position: panelPos },
            hasActivityChip && planIndex === chipPanelIndex,
            safeW,
            safeH,
            maxScale,
          );
        };

        let bestSlot: HudSlotId = nominalSlot;
        let bestDim = size;
        let bestRect = nominalRect;
        let bestScore = Infinity;

        for (let sIdx = 0; sIdx < candidateSlots.length; sIdx++) {
          const slot = candidateSlots[sIdx]!;
          const dim = slotDimensions(slot);
          const rect = liftClearOfCredit(slotToRect(slot, dim.width, dim.height, safeW, safeH));

          let score = markerBlocks(rect) ? 10_000 : 0;
          if (hitsPlaced(rect)) {
            score += 10_000;
          }
          if (laterNominalRects.some((later) => rectsIntersect(rect, later, 8))) {
            score += 300;
          }
          if (cornerReserve && rectsIntersect(rect, cornerReserve, 8)) {
            score += 800;
          }
          if (mapCreditRect && rectsIntersect(rect, mapCreditRect)) {
            score += 10_000;
          }
          if (slot !== nominalSlot) {
            const sameEdge = slot.split("-")[0] === nominalSlot.split("-")[0];
            score += sameEdge ? 120 + sIdx * 10 : 240 + sIdx * 10;
          }

          if (score < bestScore) {
            bestScore = score;
            bestSlot = slot;
            bestDim = dim;
            bestRect = rect;
          }
        }
        return { slot: bestSlot, dim: bestDim, rect: bestRect, score: bestScore };
      };

      let best = scanSlots(Infinity);
      if (panelDrawsElevationChart(panel)) {
        for (const cap of hudShrinkCaps(best.dim.scale)) {
          if (best.score < 10_000) break;
          best = scanSlots(cap);
        }
      }

      resolved = {
        rect: clampRectToViewport(best.rect, safeW, safeH, EDGE_MARGIN),
        slot: best.slot,
        scale: best.dim.scale,
        rows: best.dim.rows,
      };
    }
    huds.push(resolved);
    placedHudRects.push(resolved.rect);
  }

  const watermarkRect = placeWatermark(
    defaultWatermarkRect,
    mapCreditRect ? [...placedHudRects, mapCreditRect] : placedHudRects,
  );
  const overlayCorner = watermarkRect;
  const cornerObstacles: Rect[] = [];
  if (overlayCorner) cornerObstacles.push(overlayCorner);
  if (mapCreditRect) cornerObstacles.push(mapCreditRect);
  const bottomRightTop = (gap: number): number =>
    Math.min(
      overlayCorner ? overlayCorner.y - gap : safeH - EDGE_MARGIN,
      mapCreditRect ? mapCreditRect.y - gap : Infinity,
    );

  const rectsBeside = (obstacles: readonly Rect[], size: { width: number; height: number }): Rect[] => {
    const box = (x: number, y: number): Rect => ({ x, y, width: size.width, height: size.height });
    const columns = [EDGE_MARGIN, Math.round((safeW - size.width) / 2), safeW - EDGE_MARGIN - size.width];
    const centerY = Math.round((safeH - size.height) / 2);
    return obstacles.flatMap((obstacle) => [
      ...[obstacle.y + obstacle.height + 12, obstacle.y - 12 - size.height].flatMap((y) =>
        columns.map((x) => box(x, y)),
      ),
      ...[obstacle.x + obstacle.width + 12, obstacle.x - 12 - size.width].flatMap((x) =>
        [obstacle.y, obstacle.y + obstacle.height - size.height, centerY].map((y) => box(x, y)),
      ),
    ]);
  };

  const legendSize = estimateColorLegendSize(spec.color_by, evaluated.colorLegendStops, safeW);
  let resolvedColorLegend: StageLayoutSolution["colorLegend"] = null;
  if (legendSize) {
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    obstacles.push(...cornerObstacles);

    const lgW = legendSize.width;
    const lgH = legendSize.height;
    const legendCandidates: Rect[] = [
      { x: safeW - EDGE_MARGIN - lgW, y: EDGE_MARGIN, width: lgW, height: lgH },
      { x: EDGE_MARGIN, y: EDGE_MARGIN, width: lgW, height: lgH },
      { x: Math.round((safeW - lgW) / 2), y: EDGE_MARGIN, width: lgW, height: lgH },
      ...placedHudRects.flatMap((hudRect) => [
        {
          x: safeW - EDGE_MARGIN - lgW,
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
        {
          x: Math.round((safeW - lgW) / 2),
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
        {
          x: EDGE_MARGIN,
          y: hudRect.y + hudRect.height + 10,
          width: lgW,
          height: lgH,
        },
      ]),
      {
        x: safeW - EDGE_MARGIN - lgW,
        y: bottomRightTop(10) - lgH,
        width: lgW,
        height: lgH,
      },
      {
        x: EDGE_MARGIN,
        y: safeH - EDGE_MARGIN - lgH,
        width: lgW,
        height: lgH,
      },
      {
        x: Math.round((safeW - lgW) / 2),
        y: safeH - EDGE_MARGIN - lgH,
        width: lgW,
        height: lgH,
      },
      ...placedHudRects.flatMap((hudRect) => [
        {
          x: safeW - EDGE_MARGIN - lgW,
          y: hudRect.y - 10 - lgH,
          width: lgW,
          height: lgH,
        },
        {
          x: Math.round((safeW - lgW) / 2),
          y: hudRect.y - 10 - lgH,
          width: lgW,
          height: lgH,
        },
      ]),
    ];

    let bestLegendRect = clampRectToViewport(legendCandidates[0]!, safeW, safeH, EDGE_MARGIN);
    let bestLegendScore = Infinity;
    for (let i = 0; i < legendCandidates.length; i++) {
      const clamped = clampRectToViewport(legendCandidates[i]!, safeW, safeH, EDGE_MARGIN);
      let score = i * 4;
      for (const obs of obstacles) {
        if (rectsIntersect(clamped, obs, 8)) {
          score += 2000 + rectIntersectionArea(clamped, obs);
        }
      }
      if (score < bestLegendScore) {
        bestLegendScore = score;
        bestLegendRect = clamped;
      }
    }
    if (mapCreditRect && bestLegendScore >= 2000) {
      const free = rectsBeside(obstacles, { width: lgW, height: lgH })
        .map((rect) => clampRectToViewport(rect, safeW, safeH, EDGE_MARGIN))
        .filter((rect) => !obstacles.some((obstacle) => rectsIntersect(rect, obstacle, 8)));
      if (free.length > 0) bestLegendRect = free[0]!;
    }
    resolvedColorLegend = { rect: bestLegendRect };
  }

  const activeChapter = input.hasActiveChapterCard ?? Boolean(evaluated.chapterCard);
  let chapterSlot: StageLayoutSolution["chapterCard"] = null;
  let resolvedChapterCard: StageLayoutSolution["chapterCard"] = null;
  if (spec.show_chapter_cards || activeChapter) {
    const chBase = estimateChapterCardSize(safeW);
    const obstacles: Rect[] = [];
    obstacles.push(...placedHudRects);
    if (resolvedColorLegend) obstacles.push(resolvedColorLegend.rect);
    obstacles.push(...cornerObstacles);

    const chapterEdge = spec.chapter_card_position;
    const edgePanelRects = huds
      .filter((hud): hud is HudPlacement => hud !== null && slotToPanelPosition(hud.slot) === chapterEdge)
      .map((hud) => hud.rect);
    const placeChapterCard = (chSize: { width: number; height: number }): Rect | null => {
      const x = Math.round((safeW - chSize.width) / 2);
      const underCard = (rect: Rect): boolean => rect.x < x + chSize.width && x < rect.x + rect.width;
      const inChapterHalf = (rect: Rect): boolean =>
        chapterEdge === "top" ? rect.y + rect.height / 2 < safeH / 2 : rect.y + rect.height / 2 >= safeH / 2;
      const edgeObstacles = resolvedColorLegend ? [...cornerObstacles, resolvedColorLegend.rect] : cornerObstacles;
      const anchors = [...edgePanelRects, ...edgeObstacles.filter((rect) => inChapterHalf(rect) && underCard(rect))];
      let y: number;
      if (chapterEdge === "top") {
        y = anchors.length > 0 ? Math.max(...anchors.map((rect) => rect.y + rect.height)) + 12 : EDGE_MARGIN;
      } else {
        y = anchors.length > 0 ? Math.min(...anchors.map((rect) => rect.y)) - 12 - chSize.height : safeH - EDGE_MARGIN - chSize.height;
      }
      const rect: Rect = { x, y, width: chSize.width, height: chSize.height };
      const insideFrame = rect.y >= EDGE_MARGIN && rect.y + rect.height <= safeH - EDGE_MARGIN;
      return insideFrame && !obstacles.some((obstacle) => rectsIntersect(rect, obstacle)) ? rect : null;
    };

    let chapterScale = Math.max(
      MIN_CHAPTER_CARD_SCALE,
      largestOverlayScale(chBase, spec.chapter_card_scale * frameFactor),
    );
    let chapterRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale));
    while (!chapterRect && chapterScale > MIN_CHAPTER_CARD_SCALE) {
      chapterScale = Math.max(MIN_CHAPTER_CARD_SCALE, roundScale(chapterScale * 0.9));
      chapterRect = placeChapterCard(scaleOverlaySize(chBase, chapterScale));
    }
    chapterSlot = chapterRect ? { rect: chapterRect, scale: chapterScale } : null;
  }

  const photoResult = solvePhotoCard({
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
    chapterSlot,
    largestOverlayScale,
    roundScale,
    rectsBeside,
    bottomRightTop,
  });
  const placePhotoCard = photoResult.placePhotoCard;
  let resolvedPhotoCard = photoResult.photoCard;
  chapterSlot = photoResult.chapterSlot;

  resolvedChapterCard = activeChapter ? chapterSlot : null;

  const posterResult = solveFinalePoster({
    input,
    spec,
    evaluated,
    safeW,
    safeH,
    placedHudRects,
    cornerObstacles,
    colorLegend: resolvedColorLegend,
    chapterSlot,
    chapterCard: resolvedChapterCard,
    photoCard: resolvedPhotoCard,
    placePhotoCard,
    rectsBeside,
  });
  resolvedChapterCard = posterResult.chapterCard;
  resolvedPhotoCard = posterResult.photoCard;
  const resolvedFinalePoster = posterResult.finalePoster;

  const resolvedClimbCallouts = solveClimbCallouts({
    input,
    spec,
    followCamera,
    safeW,
    safeH,
    followPadding,
    placedHudRects,
    cornerObstacles,
    colorLegend: resolvedColorLegend,
    photoCard: resolvedPhotoCard,
    chapterCard: resolvedChapterCard,
    finalePoster: resolvedFinalePoster,
  });

  return {
    huds,
    colorLegend: resolvedColorLegend,
    photoCard: resolvedPhotoCard,
    chapterCard: resolvedChapterCard,
    finalePoster: resolvedFinalePoster,
    climbCallouts: resolvedClimbCallouts,
    watermarkRect,
    mapCreditRect,
    fitPadding,
    followPadding,
  };
}
