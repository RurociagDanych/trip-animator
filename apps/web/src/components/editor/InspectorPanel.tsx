import { useRef } from "react";
import { Camera, Sliders } from "lucide-react";
import type {
  ColorByMode,
  DirectorPreset,
  InvalidRenderSpecValue,
  MapStylePreset,
  MarkedTrailType,
  RenderSpecV2,
  StatisticsPanelConfig,
  TimelineMode,
  UnitsMode,
  VisibilityMode,
} from "../../lib/api/types";
import {
  CLIMB_CALLOUT_SCALE_DEFAULT,
  CLIMB_CALLOUT_SCALE_MAX,
  CLIMB_CALLOUT_SCALE_MIN,
  CLIMB_CALLOUT_SCALE_STEP,
  resolveClimbCalloutScale,
} from "../../lib/api/types";
import { type MarkedTrailsAvailability, toggleMarkedTrailType } from "../../lib/geo/marked-trails";
import type { WeatherSyncViewState } from "../../lib/query/useWeatherSync";
import type { InspectorSection } from "../../lib/state/editor-store";
import { HudSection } from "./inspector/HudSection";
import { CameraSection } from "./inspector/CameraSection";
import { ExportPanel } from "./ExportPanel";
import type { LocalExportSource } from "./LocalExportControls";

const MARKED_TRAIL_TOGGLES: readonly { type: MarkedTrailType; label: string }[] = [
  { type: "hiking", label: "Hiking Marked Trails" },
  { type: "cycling", label: "Cycling Marked Trails" },
  { type: "mtb", label: "MTB Marked Trails" },
];

const NO_WEATHER_STAGES: readonly { id: string; name: string }[] = [];
const NO_WEATHER_SYNC: WeatherSyncViewState = {
  syncState: undefined,
  syncFailed: false,
  onRetrySync: () => undefined,
  weather: undefined,
  weatherLoaded: false,
  weatherReloading: false,
  starting: false,
  startFailed: false,
  startLimitMessage: null,
  onRetryFetch: () => undefined,
};

const INSPECTOR_TABS: readonly { id: InspectorSection; label: string }[] = [
  { id: "route", label: "Route" },
  { id: "camera", label: "Camera" },
  { id: "hud", label: "HUD" },
  { id: "export", label: "Export" },
];

export interface InspectorPanelProps {
  projectId: string;
  section: InspectorSection;
  spec: RenderSpecV2;
  stageCount: number;
  weatherStages?: readonly { id: string; name: string }[];
  weatherSync?: WeatherSyncViewState;
  dayCount?: number;
  currentProgress?: number;
  getCurrentProgress?: () => number;
  onSelectSection: (section: InspectorSection) => void;
  onUpdateSpec: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
  onUpdateHud: (index: number, patch: Partial<StatisticsPanelConfig>) => void;
  onApplyDirectorPreset?: (preset: DirectorPreset) => void;
  suggestedUniformStageZoom?: number;
  onApplyUniformStageZoom?: () => void;
  onResetStageCameraOverrides?: () => void;
  onFlushSave: () => Promise<boolean>;
  localExportSource?: LocalExportSource;
  invalidSpecValues?: InvalidRenderSpecValue[];
  markedTrailsAvailability?: MarkedTrailsAvailability;
}

export function InspectorPanel({
  projectId,
  section,
  spec,
  stageCount,
  weatherStages = NO_WEATHER_STAGES,
  weatherSync = NO_WEATHER_SYNC,
  dayCount,
  currentProgress = 0,
  getCurrentProgress,
  onSelectSection,
  onUpdateSpec,
  onUpdateHud,
  onApplyDirectorPreset,
  suggestedUniformStageZoom,
  onApplyUniformStageZoom,
  onResetStageCameraOverrides,
  onFlushSave,
  localExportSource,
  invalidSpecValues = [],
  markedTrailsAvailability = "not-configured",
}: InspectorPanelProps) {
  const climbCalloutScaleInputRef = useRef<HTMLInputElement>(null);
  const calloutScale = resolveClimbCalloutScale(spec.climb_callout_scale);
  const isCustomCalloutScale = Math.abs(calloutScale - CLIMB_CALLOUT_SCALE_DEFAULT) >= 1e-6;

  return (
    <aside
      aria-label="Animation and render inspector"
      className="flex min-h-0 flex-col border-t border-border bg-surface lg:col-span-3 lg:border-t-0 lg:border-l"
    >
      <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
        <Sliders className="h-4 w-4 text-sky-accent" aria-hidden="true" />
        <span className="text-xs font-semibold text-ink">Inspector</span>
      </div>

      <div
        role="tablist"
        aria-label="Inspector sections"
        className="grid grid-cols-4 border-b border-border bg-canvas/50 p-1"
      >
        {INSPECTOR_TABS.map((tab) => {
          const active = section === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => onSelectSection(tab.id)}
              className={`rounded py-1.5 text-xs font-medium transition-colors ${
                active ? "bg-elevated text-sky-accent" : "text-ink-muted hover:text-ink"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto p-4 text-xs">
        {section === "route" ? (
          <div className="space-y-4">
            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Map style</span>
              <select
                aria-label="Map style"
                value={spec.map_style}
                onChange={(e) => {
                  const nextStyle = e.currentTarget.value as MapStylePreset;
                  onUpdateSpec(
                    nextStyle === "topo-relief"
                      ? { map_style: nextStyle, show_hillshade: true }
                      : { map_style: nextStyle },
                  );
                }}
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="liberty">OpenFreeMap Liberty</option>
                <option value="positron">OpenFreeMap Positron</option>
                <option value="bright">OpenFreeMap Bright</option>
                <option value="dark">OpenFreeMap Dark</option>
                <option value="topo-relief">Topo Relief</option>
                <option value="satellite-hybrid">Satellite Hybrid</option>
                <option value="editorial-mono">Editorial Monochrome</option>
              </select>
            </label>

            <div className="space-y-2">
              <label className="flex items-center gap-2 text-ink">
                <input
                  type="checkbox"
                  checked={spec.show_contour_lines}
                  onChange={(e) =>
                    onUpdateSpec({ show_contour_lines: e.currentTarget.checked })
                  }
                  className="h-4 w-4 accent-sky-accent"
                />
                <span className="font-medium">Contour Lines</span>
              </label>
              <label className="flex items-center gap-2 text-ink">
                <input
                  type="checkbox"
                  checked={spec.show_hillshade}
                  onChange={(e) =>
                    onUpdateSpec({ show_hillshade: e.currentTarget.checked })
                  }
                  className="h-4 w-4 accent-sky-accent"
                />
                <span className="font-medium">Hillshade</span>
              </label>
            </div>

            {markedTrailsAvailability !== "not-configured" ? (
              <div className="space-y-2">
                {MARKED_TRAIL_TOGGLES.map(({ type, label }) => {
                  const checked = spec.marked_trail_types.includes(type);
                  return (
                  <label key={type} className="flex items-center gap-2 text-ink">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(e) =>
                        onUpdateSpec({
                          marked_trail_types: toggleMarkedTrailType(
                            spec.marked_trail_types,
                            type,
                            e.currentTarget.checked,
                          ),
                        })
                      }
                      disabled={
                        markedTrailsAvailability !== "available" &&
                        !(checked && markedTrailsAvailability !== "loading")
                      }
                      className="h-4 w-4 accent-sky-accent disabled:cursor-not-allowed"
                    />
                    <span className="font-medium">{label}</span>
                  </label>
                  );
                })}
                {markedTrailsAvailability === "unavailable" ? (
                  <p className="text-[11px] text-ink-muted">
                    Marked Trails data is not published yet, so trails cannot be shown or rendered.
                    Saved choices apply once data is published.
                  </p>
                ) : null}
                {markedTrailsAvailability === "error" ? (
                  <p className="text-[11px] text-ink-muted">
                    Marked Trails data could not be loaded, so trails cannot be shown or rendered.
                    Saved choices apply once data is published.
                  </p>
                ) : null}
              </div>
            ) : null}

            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Trip place labels</span>
              <select
                value={spec.settlement_label_mode}
                onChange={(e) => onUpdateSpec({
                  settlement_label_mode: e.currentTarget.value === "follow_zoom" ? "follow_zoom" : "uniform",
                })}
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="uniform">Uniform across zoom levels</option>
                <option value="follow_zoom">Follow map zoom</option>
              </select>
              <span className="block text-ink-muted">
                Uniform keeps town and village labels consistent across zoom changes on supported vector maps.
              </span>
            </label>

            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Color route by</span>
              <select
                aria-label="Color route by"
                value={spec.color_by}
                onChange={(e) => onUpdateSpec({ color_by: e.currentTarget.value as ColorByMode })}
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="stage">Stage color</option>
                <option value="grade">Slope grade (%)</option>
                <option value="speed">Speed</option>
                <option value="hr">Heart rate (bpm)</option>
                <option value="watts">Power (W)</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Timeline pacing</span>
              <select
                value={spec.timeline_mode}
                onChange={(e) =>
                  onUpdateSpec({ timeline_mode: e.currentTarget.value as TimelineMode })
                }
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="distance">Constant distance speed</option>
                <option value="recorded-time">Recorded GPS timestamps</option>
              </select>
            </label>

            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Route visibility</span>
              <select
                value={spec.visibility_mode}
                onChange={(e) =>
                  onUpdateSpec({ visibility_mode: e.currentTarget.value as VisibilityMode })
                }
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="traversed">Progressive traversed path</option>
                <option value="trail">Animated comet trail</option>
                <option value="full">Full route static</option>
              </select>
            </label>

            {spec.visibility_mode === "trail" ? (
              <label className="block space-y-1">
                <div className="flex justify-between text-ink-muted">
                  <span>Trail window</span>
                  <span className="tabular-telemetry text-ink">{spec.trail_duration_seconds}s</span>
                </div>
                <input
                  type="range"
                  min={1}
                  max={30}
                  step={0.5}
                  value={spec.trail_duration_seconds}
                  onChange={(e) =>
                    onUpdateSpec({ trail_duration_seconds: Number(e.currentTarget.value) })
                  }
                  className="w-full accent-sky-accent"
                />
              </label>
            ) : null}

            <div className="grid grid-cols-2 gap-3">
              <label className="block space-y-1">
                <span className="block font-medium text-ink-muted">Default track</span>
                <div className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2 py-1.5">
                  <input
                    type="color"
                    value={spec.track_color}
                    onChange={(e) => onUpdateSpec({ track_color: e.currentTarget.value })}
                    className="h-5 w-6 cursor-pointer border-0 bg-transparent p-0"
                  />
                  <span className="tabular-telemetry text-[11px] text-ink">{spec.track_color}</span>
                </div>
              </label>

              <label className="block space-y-1">
                <span className="block font-medium text-ink-muted">Marker color</span>
                <div className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2 py-1.5">
                  <input
                    type="color"
                    value={spec.marker_color}
                    onChange={(e) => onUpdateSpec({ marker_color: e.currentTarget.value })}
                    className="h-5 w-6 cursor-pointer border-0 bg-transparent p-0"
                  />
                  <span className="tabular-telemetry text-[11px] text-ink">{spec.marker_color}</span>
                </div>
              </label>
            </div>

            <label className="block space-y-1">
              <div className="flex justify-between text-ink-muted">
                <span>Track width</span>
                <span className="tabular-telemetry text-ink">{spec.track_width_px} px</span>
              </div>
              <input
                type="range"
                min={2}
                max={16}
                step={0.5}
                value={spec.track_width_px}
                onChange={(e) => onUpdateSpec({ track_width_px: Number(e.currentTarget.value) })}
                className="w-full accent-sky-accent"
              />
            </label>

            <label className="block space-y-1.5">
              <span className="block font-medium text-ink-muted">Measurement units</span>
              <select
                value={spec.units}
                onChange={(e) => onUpdateSpec({ units: e.currentTarget.value as UnitsMode })}
                className="w-full rounded-md border border-border bg-elevated px-2.5 py-2 text-xs text-ink focus:border-sky-accent focus:outline-none"
              >
                <option value="metric">Metric (km, m, km/h)</option>
                <option value="imperial">Imperial (mi, ft, mph)</option>
              </select>
            </label>

            <label className="block space-y-1">
              <div className="flex justify-between text-ink-muted">
                <span>Telemetry smoothing</span>
                <span className="tabular-telemetry text-ink">
                  {spec.telemetry_smoothing <= 1 ? "Raw" : `${spec.telemetry_smoothing} pts`}
                </span>
              </div>
              <input
                type="range"
                aria-label="Telemetry smoothing"
                min={1}
                max={31}
                step={2}
                value={spec.telemetry_smoothing}
                onChange={(e) =>
                  onUpdateSpec({ telemetry_smoothing: Number(e.currentTarget.value) })
                }
                className="w-full accent-sky-accent"
              />
            </label>

            <div className="space-y-2 border-t border-border pt-3">
              <label className="flex items-center justify-between cursor-pointer">
                <span className="text-ink">Show overnight / transition stops</span>
                <input
                  type="checkbox"
                  checked={spec.show_overnight_stops}
                  onChange={(e) =>
                    onUpdateSpec({ show_overnight_stops: e.currentTarget.checked })
                  }
                  className="accent-sky-accent"
                />
              </label>

              <label className="flex items-center justify-between cursor-pointer">
                <span className="text-ink">Show summit callouts</span>
                <input
                  type="checkbox"
                  checked={spec.show_climb_callouts}
                  onChange={(e) =>
                    onUpdateSpec({ show_climb_callouts: e.currentTarget.checked })
                  }
                  className="accent-sky-accent"
                />
              </label>

              {spec.show_climb_callouts ? (
                <div
                  data-testid="climb-callout-duration-controls"
                  className="space-y-2.5 rounded-md border border-border/70 bg-canvas/50 p-2.5"
                >
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between gap-2 text-ink-muted">
                      <span>Tag display duration</span>
                      <div className="flex items-center gap-1.5">
                        <span className="tabular-telemetry text-ink">
                          {spec.climb_callout_duration_s <= 0
                            ? "Always"
                            : `${spec.climb_callout_duration_s}s`}
                        </span>
                        <button
                          type="button"
                          aria-pressed={spec.climb_callout_duration_s <= 0}
                          onClick={() =>
                            onUpdateSpec({
                              climb_callout_duration_s:
                                spec.climb_callout_duration_s <= 0 ? 4.0 : 0,
                            })
                          }
                          className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold transition-colors ${
                            spec.climb_callout_duration_s <= 0
                              ? "border-sky-accent bg-sky-accent/15 text-sky-accent"
                              : "border-border bg-elevated text-ink-muted hover:text-ink"
                          }`}
                        >
                          Always
                        </button>
                      </div>
                    </div>
                    <input
                      type="range"
                      aria-label="Climb tag display duration"
                      min={0}
                      max={15}
                      step={0.5}
                      value={Math.min(15, Math.max(0, spec.climb_callout_duration_s))}
                      onChange={(e) =>
                        onUpdateSpec({ climb_callout_duration_s: Number(e.currentTarget.value) })
                      }
                      className="w-full accent-sky-accent"
                    />
                  </div>
                  <div className="space-y-1.5 border-t border-border/50 pt-2">
                    <div className="flex items-center justify-between gap-2 text-ink-muted">
                      <span>Tag scale</span>
                      <div className="flex items-center gap-1.5">
                        <span className="tabular-telemetry text-ink">
                          {calloutScale.toFixed(2)}×
                        </span>
                        {isCustomCalloutScale ? (
                          <button
                            type="button"
                            aria-label="Reset summit tag scale"
                            title="Reset to 1.00×"
                            onClick={() => {
                              onUpdateSpec(
                                { climb_callout_scale: CLIMB_CALLOUT_SCALE_DEFAULT },
                                null,
                              );
                              climbCalloutScaleInputRef.current?.focus();
                            }}
                            className="rounded border border-border bg-elevated px-1.5 py-0.5 text-[10px] font-semibold text-ink-muted transition-colors hover:text-ink"
                          >
                            Reset
                          </button>
                        ) : null}
                      </div>
                    </div>
                    <input
                      ref={climbCalloutScaleInputRef}
                      type="range"
                      aria-label="Summit tag scale"
                      aria-valuetext={`${calloutScale.toFixed(2)}×`}
                      min={CLIMB_CALLOUT_SCALE_MIN}
                      max={CLIMB_CALLOUT_SCALE_MAX}
                      step={CLIMB_CALLOUT_SCALE_STEP}
                      value={calloutScale}
                      onChange={(e) => {
                        const raw = e.currentTarget.value;
                        if (raw.trim() === "") {
                          return;
                        }
                        const parsed = Number(raw);
                        if (!Number.isFinite(parsed)) {
                          return;
                        }
                        onUpdateSpec({
                          climb_callout_scale: resolveClimbCalloutScale(
                            Math.round(parsed * 100) / 100,
                          ),
                        });
                      }}
                      className="w-full accent-sky-accent"
                    />
                  </div>
                </div>
              ) : null}

              <label className="flex items-center justify-between cursor-pointer">
                <span className="text-ink">Show transfer arcs (&gt;2 km gaps)</span>
                <input
                  type="checkbox"
                  checked={spec.show_transfer_arcs}
                  onChange={(e) =>
                    onUpdateSpec({ show_transfer_arcs: e.currentTarget.checked })
                  }
                  className="accent-sky-accent"
                />
              </label>
            </div>
          </div>
        ) : null}

        {section === "camera" ? (
          <CameraSection
            spec={spec}
            stageCount={stageCount}
            dayCount={dayCount}
            currentProgress={currentProgress}
            getCurrentProgress={getCurrentProgress}
            invalidSpecValues={invalidSpecValues}
            suggestedUniformStageZoom={suggestedUniformStageZoom}
            onUpdateSpec={onUpdateSpec}
            onApplyDirectorPreset={onApplyDirectorPreset}
            onApplyUniformStageZoom={onApplyUniformStageZoom}
            onResetStageCameraOverrides={onResetStageCameraOverrides}
          />
        ) : null}

        {section === "hud" ? (
          <HudSection
            spec={spec}
            weatherStages={weatherStages}
            weatherSync={weatherSync}
            onUpdateSpec={onUpdateSpec}
            onUpdateHud={onUpdateHud}
          />
        ) : null}

        <div hidden={section !== "export"}>
          <ExportPanel
            projectId={projectId}
            spec={spec}
            stageCount={stageCount}
            onFlushSave={onFlushSave}
            localExportSource={localExportSource}
          />
        </div>
      </div>
    </aside>
  );
}
