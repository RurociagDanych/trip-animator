/** Camera and projection snapshot shapes shared by the stage canvas. */
import { type ViewportPadding, type solveStageLayout } from "../../../lib/geo/layout";
import { type MatchedPhoto } from "../../../lib/geo/photos";
import { type StopMarker } from "../../../lib/geo/timeline";

export interface ProjectedStop {
  stop: StopMarker;
  x: number;
  y: number;
}

export interface ProjectedPhoto {
  photo: MatchedPhoto;
  x: number;
  y: number;
}

export interface FitCameraSnapshot {
  boundsKey: string;
  center: [number, number];
  zoom: number;
  pitch: number;
  bearing: number;
}

export interface ProjectedPoint {
  x: number;
  y: number;
}

export interface ProjectedCameraSnapshot {
  center: [number, number];
  zoom: number;
  pitch: number;
  bearing: number;
  padding?: ViewportPadding;
  opticalScale?: number;
}

export interface ManualCameraState {
  boundsKey: string;
  progressRatio: number;
  camera: ProjectedCameraSnapshot;
}

export type StageLayout = ReturnType<typeof solveStageLayout>;

export interface CanvasGeometryStatus {
  pendingCount: number;
  errorCount: number;
  onRetryFailed?: () => void;
}

export interface TripTotals {
  distanceM: number;
  elevationGainM: number;
  movingSeconds: number;
  stageCount: number;
}

export interface TripStageCanvasHandle {
  waitForReady: () => Promise<void>;
  waitForFrameSettle: (cameraChanged?: boolean) => Promise<void>;
  redrawForLocalExport: (signal: AbortSignal, initial?: boolean) => Promise<void>;
}
