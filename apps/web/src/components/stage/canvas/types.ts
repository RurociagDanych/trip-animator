/** Camera and projection snapshot shapes shared by the stage canvas. */
import { type ViewportPadding } from "../../../lib/geo/layout";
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
