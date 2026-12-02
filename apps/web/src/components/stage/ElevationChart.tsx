import type { UnitsMode } from "../../lib/api/types";
import {
  ELEVATION_PROFILE_VIEW_H,
  ELEVATION_PROFILE_VIEW_W,
  elevationChartHeaderFontPx,
  type ElevationProfile,
} from "../../lib/geo/elevation-profile";
import { formatElevation } from "../../lib/geo/format";
import { ELEVATION_CHART_HEIGHT_PX, ELEVATION_CHART_WIDTH_PX } from "../../lib/geo/layout";

const ELEVATION_CHART_PLOT_HEIGHT_PX = 50;

export interface ElevationChartProps {
  profile: ElevationProfile | null;
  units: UnitsMode;
  /** Chart size: 1 draws the 236x84 box, other values scale it uniformly. */
  scale: number;
  box: { width: number; height: number };
}

/** Whole-trip elevation profile drawn in the panel's text colour, with the current position. */
export function ElevationChart({ profile, units, scale, box }: ElevationChartProps) {
  const grade = profile?.currentGradePct ?? null;
  const gradeLabel = grade === null ? null : `${grade >= 0 ? "+" : ""}${grade.toFixed(1)}%`;
  const elevationLabel = profile ? formatElevation(profile.currentElev, units) : "";
  const rangeLabel = profile
    ? `${formatElevation(profile.minElev, units)}–${formatElevation(profile.maxElev, units)}`
    : "";
  const headerFontPx = elevationChartHeaderFontPx(
    elevationLabel.length + rangeLabel.length + (gradeLabel?.length ?? 0),
  );

  return (
    <div
      data-testid="hud-elevation-chart"
      className="relative flex-none"
      style={{ width: `${box.width}px`, height: `${box.height}px` }}
    >
      <div
        className="absolute left-0 top-0 px-3 py-2"
        style={{
          width: `${ELEVATION_CHART_WIDTH_PX}px`,
          height: `${ELEVATION_CHART_HEIGHT_PX}px`,
          transform: `scale(${scale})`,
          transformOrigin: "top left",
        }}
      >
        {profile ? (
          <>
            <div
              className="tabular-telemetry mb-1 flex h-3.5 items-center justify-between gap-3 whitespace-nowrap leading-none"
              style={{ fontSize: `${headerFontPx}px` }}
            >
              <span data-testid="hud-elevation-chart-current" className="font-semibold">
                {elevationLabel}
              </span>
              <div className="flex items-center gap-2">
                {gradeLabel !== null ? (
                  <span
                    data-testid="hud-elevation-chart-grade"
                    className="rounded px-1 py-0.5 font-semibold"
                    style={{ backgroundColor: "color-mix(in srgb, currentColor 14%, transparent)" }}
                  >
                    {gradeLabel}
                  </span>
                ) : null}
                <span data-testid="hud-elevation-chart-range" className="opacity-70">
                  {rangeLabel}
                </span>
              </div>
            </div>
            <svg
              viewBox={`0 0 ${ELEVATION_PROFILE_VIEW_W} ${ELEVATION_PROFILE_VIEW_H}`}
              preserveAspectRatio="none"
              width={ELEVATION_CHART_WIDTH_PX - 24}
              height={ELEVATION_CHART_PLOT_HEIGHT_PX}
              aria-hidden="true"
            >
              <defs>
                <linearGradient id="elev-prog-grad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#14b8a6" stopOpacity="0.45" />
                  <stop offset="100%" stopColor="#14b8a6" stopOpacity="0.03" />
                </linearGradient>
              </defs>
              {profile.areaPath ? <path d={profile.areaPath} fill="currentColor" fillOpacity="0.1" /> : null}
              <path
                d={profile.fullPath}
                fill="none"
                stroke="currentColor"
                strokeOpacity="0.35"
                strokeWidth="1.5"
              />
              {profile.progAreaPath ? <path d={profile.progAreaPath} fill="url(#elev-prog-grad)" /> : null}
              {profile.progPath ? (
                <path d={profile.progPath} fill="none" stroke="#14b8a6" strokeWidth="2.2" />
              ) : null}
              <circle cx={profile.cursorX} cy={profile.cursorY} r="5.5" fill="#f59e0b" fillOpacity="0.28" />
              <circle
                cx={profile.cursorX}
                cy={profile.cursorY}
                r="3"
                fill="#f59e0b"
                stroke="#0d1319"
                strokeWidth="1.2"
              />
            </svg>
          </>
        ) : (
          <div className="flex h-full items-center justify-center text-[10px] opacity-70">No elevation data</div>
        )}
      </div>
    </div>
  );
}
