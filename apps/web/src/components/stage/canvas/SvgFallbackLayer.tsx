/** SVG route rendering used when WebGL is unavailable. */
import { type RenderSpecV2 } from "../../../lib/api/types";
import { resolveClimbPinLabels, truncatePinLabel } from "../../../lib/geo/climb-names";
import { type MatchedPhoto } from "../../../lib/geo/photos";
import { type ClimbProgressMarker, type EvaluatedTimelineState, type TimelineStage } from "../../../lib/geo/timeline";
import { ActivitySvgGroup } from "../../icons";

export function SvgFallbackLayer({
  stages,
  evaluated,
  spec,
  reachedPhotos = [],
  reachedClimbs = [],
  pinModeActive = false,
  onMapPinClick,
}: {
  stages: readonly TimelineStage[];
  evaluated: EvaluatedTimelineState;
  spec: RenderSpecV2;
  reachedPhotos?: readonly MatchedPhoto[];
  reachedClimbs?: readonly ClimbProgressMarker[];
  pinModeActive?: boolean;
  onMapPinClick?: (lngLat: [number, number]) => void;
}) {
  const [minLon, minLat, maxLon, maxLat] = evaluated.bounds;
  const lonSpan = Math.max(maxLon - minLon, 0.001);
  const latSpan = Math.max(maxLat - minLat, 0.001);

  const project = (lon: number, lat: number): [number, number] => {
    const x = 32 + ((lon - minLon) / lonSpan) * 336;
    const y = 195 - ((lat - minLat) / latSpan) * 165;
    return [x, y];
  };

  const namedPins = reachedClimbs
    .filter((climb) => Boolean(climb.summitName))
    .map((climb) => {
      const [cx, cy] = project(climb.summitPosition[0], climb.summitPosition[1]);
      return { climb, cx, cy };
    });
  const labelledPinIds = resolveClimbPinLabels(
    namedPins.map(({ climb, cx, cy }) => ({
      id: climb.id,
      category: climb.category,
      x: cx,
      y: cy,
      label: truncatePinLabel(climb.summitName!),
    })),
  );

  const toPolyline = (coords: [number, number][]) =>
    coords
      .map((c, idx) => {
        const [x, y] = project(c[0], c[1]);
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
      })
      .join(" ");

  const [mx, my] = project(evaluated.markerPosition[0], evaluated.markerPosition[1]);
  const activeStage = evaluated.activeStage;
  const markerAccent = activeStage?.color ?? spec.track_color;

  function handleSvgClick(e: React.MouseEvent<SVGSVGElement>) {
    if (!pinModeActive || !onMapPinClick) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const vx = ((e.clientX - rect.left) / rect.width) * 400;
    const vy = ((e.clientY - rect.top) / rect.height) * 225;
    const lon = minLon + ((vx - 32) / 336) * lonSpan;
    const lat = minLat + ((195 - vy) / 165) * latSpan;
    onMapPinClick([lon, Math.min(89.9, Math.max(-89.9, lat))]);
  }

  return (
    <div className="absolute inset-0 bg-[#0b1117]">
      <div className="topo-grid-surface absolute inset-0" aria-hidden="true" />
      <svg
        viewBox="0 0 400 225"
        preserveAspectRatio="xMidYMid meet"
        onClick={handleSvgClick}
        className={`relative h-full w-full select-none ${pinModeActive ? "cursor-crosshair" : ""}`}
        role="img"
        aria-label="Route preview canvas"
      >
        {stages.length === 0 ? (
          <path
            d="M 68 175 C 122 145, 148 92, 206 105 C 254 116, 286 72, 332 69"
            fill="none"
            stroke="#38bdf8"
            strokeOpacity={0.22}
            strokeWidth={spec.track_width_px}
            strokeLinecap="round"
          />
        ) : null}

        {evaluated.visiblePaths.map((seg) => (
          <path
            key={seg.id}
            d={toPolyline(seg.path)}
            fill="none"
            stroke={`rgb(${seg.color[0]}, ${seg.color[1]}, ${seg.color[2]})`}
            strokeWidth={spec.track_width_px}
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        ))}

        {spec.show_transfer_arcs !== false &&
          (evaluated.transferArcs ?? [])
            .filter((arc) => arc.reached && arc.waypoints.length >= 2)
            .map((arc) => (
              <path
                key={arc.id}
                data-testid={`svg-transfer-arc-${arc.id}`}
                d={toPolyline(arc.waypoints)}
                fill="none"
                stroke="#f59e0b"
                strokeOpacity={0.75}
                strokeWidth={2}
                strokeDasharray="4 3"
              />
            ))}

        {evaluated.overnightStops
          .filter((s) => s.reached)
          .map((stop) => {
            const [sx, sy] = project(stop.position[0], stop.position[1]);
            return (
              <circle
                key={stop.stageId}
                cx={sx}
                cy={sy}
                r="5"
                fill="#141c24"
                stroke="#f59e0b"
                strokeWidth="2"
              />
            );
          })}

        {spec.show_climb_callouts !== false &&
          namedPins.map(({ climb, cx, cy }) => (
            <g key={climb.id} data-testid={`svg-climb-pin-${climb.id}`}>
              <circle cx={cx} cy={cy} r="5.5" fill="#f97316" stroke="#ffffff" strokeWidth="1.5" />
              {labelledPinIds.has(climb.id) ? (
                <text
                  x={cx}
                  y={cy - 8}
                  textAnchor="middle"
                  fill="#fef3c7"
                  fontSize="7"
                  fontWeight="700"
                >
                  {truncatePinLabel(climb.summitName!)}
                </text>
              ) : null}
            </g>
          ))}

        {reachedPhotos
          .filter((p) => p.pinPosition !== null)
          .map((photo) => {
            const [px, py] = project(photo.pinPosition![0], photo.pinPosition![1]);
            return (
              <circle
                key={photo.id}
                data-testid={`svg-photo-pin-${photo.id}`}
                cx={px}
                cy={py}
                r="5"
                fill="#0f172a"
                stroke="#38bdf8"
                strokeWidth="2"
              />
            );
          })}

        {stages.length > 0 && activeStage ? (
          <g
            data-testid={`svg-activity-marker-${activeStage.activityType}`}
            transform={`translate(${mx}, ${my})`}
          >
            <circle cx={0} cy={0} r={14} fill="#0d1319" stroke={markerAccent} strokeWidth={2} />
            <g
              transform="translate(-9, -9) scale(0.75)"
              fill="none"
              stroke="#eef2f6"
              strokeWidth={1.75}
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <ActivitySvgGroup
                type={activeStage.activityType}
                accentColor={markerAccent}
                duotoneOpacity={0.28}
              />
            </g>
          </g>
        ) : stages.length > 0 ? (
          <circle
            cx={mx}
            cy={my}
            r={Math.max(5, spec.track_width_px * 1.1)}
            fill={spec.marker_color}
            stroke="#0d1319"
            strokeWidth="2"
          />
        ) : null}
      </svg>
    </div>
  );
}
