import { createContext, type ReactNode, useContext, useMemo } from "react";
import type { RenderSpecV2 } from "../../lib/api/types";
import {
  evaluateTimelineSchedule,
  type MatchedPhoto,
  type TimelineScheduleResult,
} from "../../lib/geo/photos";
import type { TimelineStage } from "../../lib/geo/timeline";
import { TelemetryChart, type TelemetryChartProps } from "../charts/TelemetryChart";
import { TripStageCanvas, type TripStageCanvasProps } from "../stage/TripStageCanvas";
import { type PlayheadStore, usePlayheadRatio } from "./share-playback";

interface PlayheadState {
  ratio: number;
  schedule: TimelineScheduleResult;
}

const PlayheadContext = createContext<PlayheadState | null>(null);

function usePlayhead(): PlayheadState {
  const value = useContext(PlayheadContext);
  if (!value) {
    throw new Error("Share playhead consumers must render inside SharePlayheadProvider");
  }
  return value;
}

export interface SharePlayheadProviderProps {
  store: PlayheadStore;
  timelineStages: readonly TimelineStage[];
  matchedPhotos: readonly MatchedPhoto[];
  spec: RenderSpecV2;
  durationS: number;
  children: ReactNode;
}

/** Evaluates the schedule once per frame and shares it with the playhead consumers below it. */
export function SharePlayheadProvider({
  store,
  timelineStages,
  matchedPhotos,
  spec,
  durationS,
  children,
}: SharePlayheadProviderProps) {
  const ratio = usePlayheadRatio(store);
  const schedule = useMemo(
    () =>
      evaluateTimelineSchedule(timelineStages, matchedPhotos, spec, ratio * durationS, durationS, false),
    [timelineStages, matchedPhotos, spec, ratio, durationS],
  );
  const value = useMemo(() => ({ ratio, schedule }), [ratio, schedule]);
  return <PlayheadContext.Provider value={value}>{children}</PlayheadContext.Provider>;
}

type PlayheadCanvasProps = Omit<
  TripStageCanvasProps,
  "progressRatio" | "travelDurationS" | "cinematicMapZoom" | "activePhoto"
>;

/** Stage canvas wired to the scheduled playhead. */
export function ShareStageCanvas(props: PlayheadCanvasProps) {
  const { schedule } = usePlayhead();
  return (
    <TripStageCanvas
      {...props}
      progressRatio={schedule.progressRatio}
      travelDurationS={schedule.travelDurationS}
      cinematicMapZoom={schedule.cinematicMapZoom}
      activePhoto={schedule.activePhoto}
    />
  );
}

export interface ShareScrubberProps {
  onSeek: (ratio: number) => void;
  className?: string;
}

/** Timeline range input that follows the playhead. */
export function ShareScrubber({ onSeek, className }: ShareScrubberProps) {
  const { schedule } = usePlayhead();
  return (
    <input
      type="range"
      min={0}
      max={1000}
      value={Math.round(schedule.progressRatio * 1000)}
      aria-label="Timeline scrubber"
      onChange={(e) => onSeek(Number(e.currentTarget.value) / 1000)}
      className={className}
    />
  );
}

/** Badge shown while the playhead is held on a photo. */
export function SharePhotoPauseIndicator({ spec }: { spec: RenderSpecV2 }) {
  const { schedule } = usePlayhead();
  if (!(spec.pause_on_photo || spec.photo_card_style === "cinematic_stop") || !schedule.activePhoto) {
    return null;
  }
  return (
    <span
      data-testid="photo-pause-indicator"
      className="shrink-0 rounded border border-amber-accent/50 bg-amber-accent/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-accent"
    >
      Paused at photo
    </span>
  );
}

/** Elapsed over total seconds readout. */
export function ShareTimeLabel({ durationS }: { durationS: number }) {
  const { ratio } = usePlayhead();
  return (
    <span className="tabular-telemetry shrink-0 text-xs text-ink-muted">
      {(ratio * durationS).toFixed(1)}s /{" "}
      {Number(durationS.toFixed(1))}s
    </span>
  );
}

/** Telemetry chart wired to the scheduled playhead. */
export function ShareTelemetryChart(props: Omit<TelemetryChartProps, "progressRatio">) {
  const { schedule } = usePlayhead();
  return <TelemetryChart {...props} progressRatio={schedule.progressRatio} />;
}
