/** Hud slot ordering, slot rects and watermark placement. */
import {
  type PanelPosition,
} from "../../api/types";
import {
  EDGE_MARGIN,
  WATERMARK_PANEL_GAP,
} from "./constants";
import {
  clampRectToViewport,
  rectsIntersect,
} from "./geometry";
import {
  type HudSlotId,
  type Rect,
  type ViewportPadding,
} from "./types";

export function positionToNominalSlot(pos: PanelPosition): HudSlotId {
  switch (pos) {
    case "top":
      return "top-center";
    case "bottom":
      return "bottom-center";
    case "left":
      return "left-center";
    case "right":
      return "right-center";
  }
}

export function slotToRect(
  slot: HudSlotId,
  width: number,
  height: number,
  viewportW: number,
  viewportH: number,
): Rect {
  let x = EDGE_MARGIN;
  let y = EDGE_MARGIN;

  switch (slot) {
    case "top-center":
      x = (viewportW - width) / 2;
      y = EDGE_MARGIN;
      break;
    case "top-left":
      x = EDGE_MARGIN;
      y = EDGE_MARGIN;
      break;
    case "top-right":
      x = viewportW - EDGE_MARGIN - width;
      y = EDGE_MARGIN;
      break;
    case "bottom-center":
      x = (viewportW - width) / 2;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "bottom-left":
      x = EDGE_MARGIN;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "bottom-right":
      x = viewportW - EDGE_MARGIN - width;
      y = viewportH - EDGE_MARGIN - height;
      break;
    case "left-center":
      x = EDGE_MARGIN;
      y = (viewportH - height) / 2;
      break;
    case "right-center":
      x = viewportW - EDGE_MARGIN - width;
      y = (viewportH - height) / 2;
      break;
  }

  return clampRectToViewport({ x, y, width, height }, viewportW, viewportH, EDGE_MARGIN);
}

export function clampViewportPadding(
  pad: ViewportPadding,
  viewportW: number,
  viewportH: number,
  maxRatio = 0.55,
): ViewportPadding {
  let { top, bottom, left, right } = pad;
  const maxHoriz = Math.max(16, Math.floor(viewportW * maxRatio));
  const maxVert = Math.max(16, Math.floor(viewportH * maxRatio));

  if (left + right > maxHoriz) {
    const scale = maxHoriz / (left + right);
    left = Math.floor(left * scale);
    right = Math.floor(right * scale);
  }
  if (top + bottom > maxVert) {
    const scale = maxVert / (top + bottom);
    top = Math.floor(top * scale);
    bottom = Math.floor(bottom * scale);
  }
  return {
    top: Math.max(0, Math.round(top)),
    bottom: Math.max(0, Math.round(bottom)),
    left: Math.max(0, Math.round(left)),
    right: Math.max(0, Math.round(right)),
  };
}

export function clampFitTrackPadding(
  pad: ViewportPadding,
  canvasW: number,
  canvasH: number,
): ViewportPadding {
  return clampViewportPadding(pad, Math.max(120, canvasW), Math.max(120, canvasH), 0.35);
}

export function getSlotOrderForPreferred(preferred: HudSlotId): HudSlotId[] {
  switch (preferred) {
    case "top-center":
      return [
        "top-center",
        "top-right",
        "top-left",
        "right-center",
        "left-center",
        "bottom-center",
        "bottom-right",
        "bottom-left",
      ];
    case "bottom-center":
      return [
        "bottom-center",
        "bottom-right",
        "bottom-left",
        "right-center",
        "left-center",
        "top-center",
        "top-right",
        "top-left",
      ];
    case "left-center":
      return [
        "left-center",
        "top-left",
        "bottom-left",
        "right-center",
        "top-center",
        "bottom-center",
      ];
    case "right-center":
      return [
        "right-center",
        "top-right",
        "bottom-right",
        "left-center",
        "top-center",
        "bottom-center",
      ];
    default:
      return [preferred, "top-center", "bottom-center", "top-right", "bottom-right"];
  }
}

export function slotToPanelPosition(slot: HudSlotId): PanelPosition {
  if (slot.startsWith("left")) return "left";
  if (slot.startsWith("right")) return "right";
  if (slot.startsWith("bottom")) return "bottom";
  return "top";
}

export function pointToRectMinDistSq(px: number, py: number, r: Rect): number {
  const dx = px < r.x ? r.x - px : px > r.x + r.width ? px - (r.x + r.width) : 0;
  const dy = py < r.y ? r.y - py : py > r.y + r.height ? py - (r.y + r.height) : 0;
  return dx * dx + dy * dy;
}

export function placeWatermark(
  defaultRect: Rect | null,
  hudRects: readonly Rect[],
): Rect | null {
  if (!defaultRect) return null;
  const covering = hudRects.filter((hud) => rectsIntersect(defaultRect, hud));
  if (covering.length === 0) return defaultRect;
  const isFree = (rect: Rect): boolean => !hudRects.some((hud) => rectsIntersect(rect, hud));
  const topmost = Math.min(...covering.map((hud) => hud.y));
  const candidates: Rect[] = [
    { ...defaultRect, y: topmost - WATERMARK_PANEL_GAP - defaultRect.height },
    { ...defaultRect, y: EDGE_MARGIN },
    { ...defaultRect, x: EDGE_MARGIN, y: EDGE_MARGIN },
  ];
  return candidates.find((rect) => rect.y >= EDGE_MARGIN && isFree(rect)) ?? defaultRect;
}
