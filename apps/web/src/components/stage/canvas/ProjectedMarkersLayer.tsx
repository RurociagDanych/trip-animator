/** Stop, photo, climb and activity markers projected over the map. */
import { Camera, Mountain } from "lucide-react";
import { type RenderSpecV2 } from "../../../lib/api/types";
import { formatElevation } from "../../../lib/geo/format";
import { PIN_LABEL_RISE_PX, truncatePinLabel } from "../../../lib/geo/climb-names";
import { leaderEndpointForRect } from "../../../lib/geo/layout";
import { type ClimbProgressMarker, type EvaluatedTimelineState } from "../../../lib/geo/timeline";
import { ActivityMarkerBadge } from "../../icons";
import { FrameLayer } from "./FrameLayer";
import { TransitionGlyph } from "./TransitionGlyph";
import { type ProjectedPhoto, type ProjectedPoint, type ProjectedStop, type StageLayout } from "./types";

export interface ProjectedMarkersLayerProps {
  projectedStops: readonly ProjectedStop[];
  projectedPhotos: readonly ProjectedPhoto[];
  projectedMarker: ProjectedPoint | null;
  climbPinLabels: readonly { climb: ClimbProgressMarker; x: number; y: number; opacity: number }[];
  activeClimbs: readonly ClimbProgressMarker[];
  climbOpacityById: ReadonlyMap<string, number>;
  renderedCalloutSlots: StageLayout["climbCallouts"];
  layout: StageLayout;
  evaluated: EvaluatedTimelineState;
  spec: RenderSpecV2;
  frameSize: { width: number; height: number };
  overlayScale: number;
  renderMode: "interactive" | "deterministic";
}

export function ProjectedMarkersLayer({
  projectedStops,
  projectedPhotos,
  projectedMarker,
  climbPinLabels,
  activeClimbs,
  climbOpacityById,
  renderedCalloutSlots,
  layout,
  evaluated,
  spec,
  frameSize,
  overlayScale,
  renderMode,
}: ProjectedMarkersLayerProps) {
  return (
    <div className="pointer-events-none absolute inset-0 z-10 overflow-hidden">
      {projectedStops.map(({ stop, x, y }) => (
        <div
          key={stop.stageId}
          data-testid={`stop-marker-${stop.stageId}`}
          className="absolute flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-amber-accent bg-canvas/90 text-amber-accent shadow-md"
          style={{ left: `${x}px`, top: `${y}px` }}
          title={`Day ${stop.dayIndex}: ${stop.name}`}
        >
          <TransitionGlyph icon={stop.transition} />
        </div>
      ))}

      {spec.show_climb_callouts !== false && layout.climbCallouts.length > 0
        ? (() => {
            const climbById = new Map(activeClimbs.map((c) => [c.id, c]));
            const renderedSlots = renderedCalloutSlots;
            if (renderedSlots.length === 0) return null;
            return (
              <FrameLayer frame={frameSize} scale={overlayScale} testId="climb-overlay-layer">
                <svg
                  data-testid="climb-callout-leaders"
                  viewBox={`0 0 ${frameSize.width} ${frameSize.height}`}
                  className="pointer-events-none absolute inset-0 h-full w-full"
                  aria-hidden="true"
                >
                  {renderedSlots.map((slot) => {
                    const [edgeX, edgeY] = leaderEndpointForRect(
                      slot.rect,
                      slot.anchorX,
                      slot.anchorY,
                    );
                    const opacity = Number((climbOpacityById.get(slot.id) ?? 1).toFixed(3));
                    const leaderStrokeWidth = Number(
                      Math.max(1.25, Math.min(2.5, 1.5 * Math.sqrt(slot.scale))).toFixed(2),
                    );
                    const anchorRadius = Number(
                      Math.max(2.75, Math.min(5, 3.5 * Math.sqrt(slot.scale))).toFixed(2),
                    );
                    return (
                      <g
                        key={slot.id}
                        data-testid={`climb-leader-group-${slot.id}`}
                        style={{ opacity }}
                      >
                        <line
                          x1={slot.anchorX}
                          y1={slot.anchorY}
                          x2={edgeX}
                          y2={edgeY}
                          stroke="rgba(13, 19, 25, 0.72)"
                          strokeWidth={leaderStrokeWidth + 1.5}
                          strokeLinecap="round"
                        />
                        <line
                          data-testid={`climb-leader-${slot.id}`}
                          x1={slot.anchorX}
                          y1={slot.anchorY}
                          x2={edgeX}
                          y2={edgeY}
                          stroke="rgba(251, 146, 60, 0.92)"
                          strokeWidth={leaderStrokeWidth}
                          strokeLinecap="round"
                        />
                        <circle
                          cx={slot.anchorX}
                          cy={slot.anchorY}
                          r={anchorRadius + 1.25}
                          fill="none"
                          stroke="rgba(13, 19, 25, 0.72)"
                          strokeWidth={1.25}
                        />
                        <circle
                          data-testid={`climb-anchor-${slot.id}`}
                          cx={slot.anchorX}
                          cy={slot.anchorY}
                          r={anchorRadius}
                          fill="#f97316"
                          stroke="#ffffff"
                          strokeWidth={1.5}
                        />
                      </g>
                    );
                  })}
                </svg>
                {renderedSlots.map((slot) => {
                  const climb = climbById.get(slot.id)!;
                  const opacity = climbOpacityById.get(slot.id) ?? 1;
                  const s = slot.scale;
                  const fontSizePx = Math.max(7, Math.round(9 * s * 10) / 10);
                  const iconSizePx = Math.max(8, Math.round(10 * s));
                  const gapPx = Math.max(2, Math.round(4 * s));
                  const padXPx = Math.max(4, Math.round(6 * s));
                  const padYPx = Math.max(2, Math.round(2 * s));
                  const radiusPx = Math.max(3, Math.round(4 * s));
                  return (
                    <div
                      key={slot.id}
                      data-testid={`climb-callout-${slot.id}`}
                      data-callout-scale={s.toFixed(2)}
                      className="absolute flex items-center"
                      style={{
                        left: `${slot.rect.x}px`,
                        top: `${slot.rect.y}px`,
                        width: `${slot.rect.width}px`,
                        height: `${slot.rect.height}px`,
                        opacity: Number(opacity.toFixed(3)),
                      }}
                    >
                      <div
                        className="inline-flex h-full w-full items-center overflow-hidden border border-orange-400/60 bg-canvas/92 font-semibold text-ink shadow-md backdrop-blur-sm"
                        style={{
                          fontSize: `${fontSizePx}px`,
                          lineHeight: 1.2,
                          gap: `${gapPx}px`,
                          paddingInline: `${padXPx}px`,
                          paddingBlock: `${padYPx}px`,
                          borderRadius: `${radiusPx}px`,
                        }}
                      >
                        <Mountain
                          className="shrink-0 text-orange-400"
                          style={{ width: `${iconSizePx}px`, height: `${iconSizePx}px` }}
                          aria-hidden="true"
                        />
                        <span className="min-w-0 flex-1 truncate">{climb.summitName}</span>
                        <span className="tabular-telemetry shrink-0 text-ink-muted">
                          {formatElevation(climb.summitElevM, spec.units)}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </FrameLayer>
            );
          })()
        : null}

      {climbPinLabels.length > 0 ? (
        <FrameLayer frame={frameSize} scale={overlayScale} testId="climb-pin-label-layer">
          {climbPinLabels.map(({ climb, x, y, opacity }) => (
            <div
              key={climb.id}
              data-testid={`climb-pin-label-${climb.id}`}
              className="absolute -translate-x-1/2 whitespace-nowrap text-[10px] font-bold leading-3 text-amber-100 [text-shadow:0_1px_2px_rgba(0,0,0,0.9)]"
              style={{
                left: `${x}px`,
                top: `${y - PIN_LABEL_RISE_PX}px`,
                opacity: Number(opacity.toFixed(3)),
              }}
            >
              {truncatePinLabel(climb.summitName!)}
            </div>
          ))}
        </FrameLayer>
      ) : null}

      {projectedPhotos.map(({ photo, x, y }) => (
        <div
          key={photo.id}
          data-testid={`photo-pin-${photo.id}`}
          className="absolute flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-sky-accent bg-canvas/90 text-sky-accent shadow-md"
          style={{ left: `${x}px`, top: `${y}px` }}
          title={photo.caption ?? "Photo stop"}
        >
          <Camera className="h-3 w-3" aria-hidden="true" />
        </div>
      ))}

      {projectedMarker && evaluated.activeStage ? (
        <div
          className="absolute -translate-x-1/2 -translate-y-1/2"
          style={{ left: `${projectedMarker.x}px`, top: `${projectedMarker.y}px` }}
        >
          <ActivityMarkerBadge
            type={evaluated.activeStage.activityType}
            colorHex={evaluated.activeStage.color || spec.track_color}
            sizePx={renderMode === "deterministic" ? 32 : 28}
            pulse={renderMode === "interactive"}
            title={evaluated.activeStage.name}
          />
        </div>
      ) : null}
    </div>
  );
}
