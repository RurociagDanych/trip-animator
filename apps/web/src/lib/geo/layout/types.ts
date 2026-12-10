/** Public type definitions for the stage layout solver. */
import type { ClimbCategory, PhotoCardStyle, RenderSpecV2 } from "../../api/types";
import type {
  ClimbProgressMarker,
  EvaluatedTimelineState,
  TimelineStage,
} from "../timeline";

export interface ClimbCalloutTarget {
  id: string;
  screenX: number;
  screenY: number;
  summitName?: string | null;
  elevLabel?: string;
  category?: ClimbCategory;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ViewportPadding {
  top: number;
  bottom: number;
  left: number;
  right: number;
}

export type HudSlotId =
  | "top-center"
  | "top-left"
  | "top-right"
  | "bottom-center"
  | "bottom-left"
  | "bottom-right"
  | "left-center"
  | "right-center";

export interface ScreenProjection {
  x: number;
  y: number;
  visible: boolean;
}

export interface ClimbCalloutSlot {
  id: string;
  rect: Rect;
  anchorX: number;
  anchorY: number;
  scale: number;
}

export interface HudPlacement {
  rect: Rect;
  slot: HudSlotId;
  scale: number;
  rows: HudRowCount;
}

export type HudRowCount = 1 | 2;

export interface StageLayoutSolution {
  huds: (HudPlacement | null)[];
  colorLegend: {
    rect: Rect;
  } | null;
  photoCard: {
    rect: Rect;
    corner: "top-right" | "bottom-right" | "top-left" | "bottom-left";
    style: PhotoCardStyle;
    scale: number;
  } | null;
  chapterCard: {
    rect: Rect;
    scale: number;
  } | null;
  finalePoster: {
    rect: Rect;
  } | null;
  climbCallouts: ClimbCalloutSlot[];
  watermarkRect: Rect | null;
  mapCreditRect: Rect | null;
  fitPadding: ViewportPadding;
  followPadding: ViewportPadding;
}

export interface SolveStageLayoutInput {
  stages: readonly TimelineStage[];
  spec: RenderSpecV2;
  evaluated: EvaluatedTimelineState;
  viewportW: number;
  viewportH: number;
  isPreview: boolean;
  hasActivePhoto: boolean;
  hasActiveChapterCard?: boolean;
  hasActiveFinalePoster?: boolean;
  climbCalloutTargets?: readonly ClimbCalloutTarget[];
  climbMarkers?: readonly ClimbProgressMarker[];
  followCamera?: {
    center: [number, number];
    zoom: number;
    pitch: number;
    bearing: number;
    opticalScale?: number;
  };
  markerScreen?: { x: number; y: number } | null;
  travelDurationS?: number;
  mapCredits?: readonly string[];
}
