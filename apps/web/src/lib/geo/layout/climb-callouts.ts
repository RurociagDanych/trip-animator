/** Climb summit callout pill placement with leader lines. */
import {
  type RenderSpecV2,
  resolveClimbCalloutScale,
} from "../../api/types";
import {
  CATEGORY_RANK,
  CLIMB_CALLOUT_MIN_W,
  estimateClimbCalloutWidth,
} from "../climb-names";
import {
  formatElevation,
} from "../format";
import {
  EDGE_MARGIN,
} from "./constants";
import {
  clampRectToViewport,
  leaderEndpointForRect,
  projectLngLatToScreen,
  rectsIntersect,
  segmentsProperlyIntersect,
} from "./geometry";
import {
  type ClimbCalloutSlot,
  type ClimbCalloutTarget,
  type Rect,
  type SolveStageLayoutInput,
  type StageLayoutSolution,
  type ViewportPadding,
} from "./types";

export interface ClimbCalloutContext {
  input: SolveStageLayoutInput;
  spec: RenderSpecV2;
  followCamera: SolveStageLayoutInput["followCamera"];
  safeW: number;
  safeH: number;
  followPadding: ViewportPadding;
  placedHudRects: readonly Rect[];
  cornerObstacles: readonly Rect[];
  colorLegend: StageLayoutSolution["colorLegend"];
  photoCard: StageLayoutSolution["photoCard"];
  chapterCard: StageLayoutSolution["chapterCard"];
  finalePoster: StageLayoutSolution["finalePoster"];
}

export function solveClimbCallouts(ctx: ClimbCalloutContext): ClimbCalloutSlot[] {
  const {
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
  } = ctx;

  const resolvedClimbCallouts: ClimbCalloutSlot[] = [];
  const calloutTargets: ClimbCalloutTarget[] = [];
  const isCalloutAnchorOnScreen = (screenX: number, screenY: number) =>
    Number.isFinite(screenX) &&
    Number.isFinite(screenY) &&
    screenX >= -24 &&
    screenX <= safeW + 24 &&
    screenY >= -24 &&
    screenY <= safeH + 24;

  if (spec.show_climb_callouts !== false) {
    if (input.climbCalloutTargets && input.climbCalloutTargets.length > 0) {
      for (const target of input.climbCalloutTargets) {
        if (isCalloutAnchorOnScreen(target.screenX, target.screenY)) {
          calloutTargets.push(target);
        }
      }
    } else if (input.climbMarkers && followCamera) {
      for (const c of input.climbMarkers) {
        if (!c.reached || !c.summitName) continue;
        const scr = projectLngLatToScreen(
          c.summitPosition,
          followCamera.center,
          followCamera.zoom,
          followCamera.pitch,
          followCamera.bearing,
          safeW,
          safeH,
          followPadding,
          followCamera.opticalScale,
        );
        if (scr.visible && isCalloutAnchorOnScreen(scr.x, scr.y)) {
          calloutTargets.push({
            id: c.id,
            screenX: scr.x,
            screenY: scr.y,
            summitName: c.summitName,
            elevLabel: formatElevation(c.summitElevM, spec.units),
            category: c.category,
          });
        }
      }
    }
  }

  if (calloutTargets.length > 0) {
    const BASE_CALLOUT_HEIGHT = 32;
    const ANCHOR_KEEPOUT_PENALTY = 240;
    const LEADER_CROSSING_PENALTY = 420;
    const calloutScale = resolveClimbCalloutScale(spec.climb_callout_scale);
    const pillH = Math.round(BASE_CALLOUT_HEIGHT * calloutScale);
    const staticGap = 6;
    const pillGap = Math.max(6, Math.round(8 * Math.min(1.5, calloutScale)));
    const staticObstacles: Rect[] = [];
    staticObstacles.push(...placedHudRects);
    if (resolvedColorLegend) staticObstacles.push(resolvedColorLegend.rect);
    if (resolvedPhotoCard) staticObstacles.push(resolvedPhotoCard.rect);
    if (resolvedChapterCard) staticObstacles.push(resolvedChapterCard.rect);
    if (resolvedFinalePoster) staticObstacles.push(resolvedFinalePoster.rect);
    staticObstacles.push(...cornerObstacles);

    const anchorKeepoutRadius = Math.max(8, Math.round(9 * Math.min(1.4, calloutScale)));
    const cardinalDirs: readonly [number, number][] = [
      [0, -1],
      [1, 0],
      [-1, 0],
      [0, 1],
    ];
    const radialDirs: readonly [number, number][] = [
      [0, -1],
      [1, 0],
      [-1, 0],
      [0, 1],
      [Math.SQRT1_2, -Math.SQRT1_2],
      [-Math.SQRT1_2, -Math.SQRT1_2],
      [Math.SQRT1_2, Math.SQRT1_2],
      [-Math.SQRT1_2, Math.SQRT1_2],
    ];
    const ringMultipliers = [1, 2, 3, 4];
    const maxGridLeaderLen = Math.max(240, Math.round(Math.min(safeW, safeH) * 0.65));

    const orderedTargets = calloutTargets
      .map((target, index) => ({
        target,
        index,
        rank: target.category ? CATEGORY_RANK[target.category] : 5,
      }))
      .sort((a, b) => a.rank - b.rank || a.index - b.index)
      .map((entry) => entry.target);

    const placedLeaders: { ax: number; ay: number; ex: number; ey: number }[] = [];

    const isValidCandidate = (cand: Rect): boolean => {
      for (const obs of staticObstacles) {
        if (rectsIntersect(cand, obs, staticGap)) {
          return false;
        }
      }
      for (const placed of resolvedClimbCallouts) {
        if (rectsIntersect(cand, placed.rect, pillGap)) {
          return false;
        }
      }
      return true;
    };

    const scoreCandidate = (
      cand: Rect,
      anchorX: number,
      anchorY: number,
      dirPenalty: number,
    ): { score: number; hasPenalty: boolean; edgeX: number; edgeY: number; leaderLen: number } => {
      const [edgeX, edgeY] = leaderEndpointForRect(cand, anchorX, anchorY);
      const leaderLen = Math.hypot(edgeX - anchorX, edgeY - anchorY);
      const centerDist = Math.hypot(
        cand.x + cand.width / 2 - anchorX,
        cand.y + cand.height / 2 - anchorY,
      );
      let score = leaderLen * 2.2 + centerDist * 0.45 + dirPenalty;
      let hasPenalty = false;
      for (const other of calloutTargets) {
        if (
          other.screenX >= cand.x - anchorKeepoutRadius &&
          other.screenX <= cand.x + cand.width + anchorKeepoutRadius &&
          other.screenY >= cand.y - anchorKeepoutRadius &&
          other.screenY <= cand.y + cand.height + anchorKeepoutRadius
        ) {
          score += ANCHOR_KEEPOUT_PENALTY;
          hasPenalty = true;
        }
      }
      for (const placed of placedLeaders) {
        if (
          segmentsProperlyIntersect(
            anchorX,
            anchorY,
            edgeX,
            edgeY,
            placed.ax,
            placed.ay,
            placed.ex,
            placed.ey,
          )
        ) {
          score += LEADER_CROSSING_PENALTY;
          hasPenalty = true;
        }
      }
      return { score, hasPenalty, edgeX, edgeY, leaderLen };
    };

    for (const target of orderedTargets) {
      const basePillW = target.summitName
        ? estimateClimbCalloutWidth(target.summitName, target.elevLabel ?? "")
        : CLIMB_CALLOUT_MIN_W;
      const pillW = Math.round(basePillW * calloutScale);
      if (pillW > safeW - EDGE_MARGIN * 2 || pillH > safeH - EDGE_MARGIN * 2) {
        continue;
      }

      const baseGap = Math.max(12, Math.round(12 * Math.min(1.5, calloutScale)));
      const ringStep = Math.max(pillH + pillGap, Math.round(28 * calloutScale));
      let chosenRect: Rect | null = null;
      let chosenEdgeX = target.screenX;
      let chosenEdgeY = target.screenY;
      let bestScore = Infinity;
      let bestHasPenalty = true;

      for (let dIdx = 0; dIdx < cardinalDirs.length; dIdx++) {
        const [dx, dy] = cardinalDirs[dIdx]!;
        const gap = dx !== 0 ? Math.round(14 * Math.min(1.5, calloutScale)) : baseGap;
        const rawX =
          target.screenX + dx * (gap + (dx !== 0 ? pillW / 2 : 0)) - pillW / 2;
        const rawY =
          target.screenY + dy * (gap + (dy !== 0 ? pillH / 2 : 0)) - pillH / 2;
        const cand = clampRectToViewport(
          {
            x: rawX,
            y: rawY,
            width: pillW,
            height: pillH,
          },
          safeW,
          safeH,
          EDGE_MARGIN,
        );
        if (!isValidCandidate(cand)) {
          continue;
        }
        const evaluated = scoreCandidate(cand, target.screenX, target.screenY, dIdx * 3);
        if (evaluated.score < bestScore) {
          bestScore = evaluated.score;
          bestHasPenalty = evaluated.hasPenalty;
          chosenRect = cand;
          chosenEdgeX = evaluated.edgeX;
          chosenEdgeY = evaluated.edgeY;
        }
      }

      if (!chosenRect || bestHasPenalty) {
        for (let rIdx = 0; rIdx < ringMultipliers.length; rIdx++) {
          const ringRadius = baseGap + ringMultipliers[rIdx]! * ringStep;
          let foundCleanInRing = false;
          for (let dIdx = 0; dIdx < radialDirs.length; dIdx++) {
            const [dx, dy] = radialDirs[dIdx]!;
            const rawX =
              target.screenX +
              dx * (ringRadius + (Math.abs(dx) > 1e-4 ? pillW / 2 : 0)) -
              pillW / 2;
            const rawY =
              target.screenY +
              dy * (ringRadius + (Math.abs(dy) > 1e-4 ? pillH / 2 : 0)) -
              pillH / 2;
            const cand = clampRectToViewport(
              {
                x: rawX,
                y: rawY,
                width: pillW,
                height: pillH,
              },
              safeW,
              safeH,
              EDGE_MARGIN,
            );
            if (!isValidCandidate(cand)) {
              continue;
            }
            const evaluated = scoreCandidate(
              cand,
              target.screenX,
              target.screenY,
              dIdx * 3 + (rIdx + 1) * 6,
            );
            if (!evaluated.hasPenalty) {
              foundCleanInRing = true;
            }
            if (evaluated.score < bestScore) {
              bestScore = evaluated.score;
              chosenRect = cand;
              chosenEdgeX = evaluated.edgeX;
              chosenEdgeY = evaluated.edgeY;
            }
          }
          if (foundCleanInRing) {
            break;
          }
        }
      }

      if (!chosenRect) {
        const usableW = safeW - EDGE_MARGIN * 2 - pillW;
        const usableH = safeH - EDGE_MARGIN * 2 - pillH;
        const gridCols =
          usableW <= 0
            ? 1
            : Math.min(4, Math.max(usableW >= 32 ? 3 : 2, Math.floor(usableW / Math.max(60, pillW)) + 1));
        const gridRows =
          usableH <= 0
            ? 1
            : Math.min(
                5,
                Math.max(usableH >= 32 ? 3 : 2, Math.floor(usableH / Math.max(44, pillH + pillGap)) + 1),
              );
        for (let gy = 0; gy < gridRows; gy++) {
          const y =
            gridRows === 1
              ? EDGE_MARGIN
              : Math.round(EDGE_MARGIN + (usableH * gy) / (gridRows - 1));
          for (let gx = 0; gx < gridCols; gx++) {
            const x =
              gridCols === 1
                ? EDGE_MARGIN
                : Math.round(EDGE_MARGIN + (usableW * gx) / (gridCols - 1));
            const cand: Rect = { x, y, width: pillW, height: pillH };
            if (!isValidCandidate(cand)) {
              continue;
            }
            const evaluated = scoreCandidate(cand, target.screenX, target.screenY, 80);
            if (evaluated.leaderLen > maxGridLeaderLen) {
              continue;
            }
            if (evaluated.score < bestScore) {
              bestScore = evaluated.score;
              chosenRect = cand;
              chosenEdgeX = evaluated.edgeX;
              chosenEdgeY = evaluated.edgeY;
            }
          }
        }
      }

      if (chosenRect) {
        resolvedClimbCallouts.push({
          id: target.id,
          rect: chosenRect,
          anchorX: target.screenX,
          anchorY: target.screenY,
          scale: calloutScale,
        });
        placedLeaders.push({
          ax: target.screenX,
          ay: target.screenY,
          ex: chosenEdgeX,
          ey: chosenEdgeY,
        });
      }
    }
  }

  return resolvedClimbCallouts;
}
