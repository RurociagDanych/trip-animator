/** One statistics HUD panel editor: toggles, colors, sizes and metric ordering. */
import { ArrowDown, ArrowUp } from "lucide-react";
import type {
  ElevationChartSide,
  PanelPosition,
  StatisticMetric,
  StatisticsPanelConfig,
} from "../../../lib/api/types";
import { ALL_STATISTIC_METRICS, isWeatherStatisticMetric } from "../../../lib/api/types";
import type { WeatherSyncViewState } from "../../../lib/query/useWeatherSync";
import { WeatherStatusLine } from "../WeatherStatusLine";
import { OverlayScaleSlider } from "./OverlayScaleSlider";

const METRIC_LABELS: Record<StatisticMetric, string> = {
  date: "Date",
  time: "Local time",
  "trip-day": "Trip day",
  "elapsed-time": "Elapsed time",
  speed: "Speed",
  elevation: "Elevation",
  "distance-travelled": "Distance travelled",
  "distance-remaining": "Distance remaining",
  grade: "Grade",
  hr: "Heart rate",
  power: "Power",
  vam: "VAM",
  "weather-temperature": "Temperature (weather)",
  "weather-conditions": "Conditions (weather)",
  "weather-wind": "Wind (weather)",
  "weather-precipitation": "Precipitation (weather)",
};

interface StatisticsPanelSectionProps {
  index: number;
  hud: StatisticsPanelConfig;
  takenPositions: PanelPosition[];
  canRemove: boolean;
  weatherStages: readonly { id: string; name: string }[];
  weatherSync: WeatherSyncViewState;
  showWeatherStatus: boolean;
  onUpdate: (patch: Partial<StatisticsPanelConfig>) => void;
  onRemove: () => void;
}

export function StatisticsPanelSection({
  index,
  hud,
  takenPositions,
  canRemove,
  weatherStages,
  weatherSync,
  showWeatherStatus,
  onUpdate,
  onRemove,
}: StatisticsPanelSectionProps) {
  const weatherUnavailable =
    weatherSync.syncState !== undefined && !weatherSync.syncState.weather_available;

  function toggleMetric(metric: StatisticMetric) {
    const exists = hud.metrics.includes(metric);
    const next = exists ? hud.metrics.filter((m) => m !== metric) : [...hud.metrics, metric];
    onUpdate({ metrics: next });
  }

  function moveMetric(metric: StatisticMetric, direction: -1 | 1) {
    const idx = hud.metrics.indexOf(metric);
    const target = idx + direction;
    if (idx < 0 || target < 0 || target >= hud.metrics.length) return;
    const next = [...hud.metrics];
    const [item] = next.splice(idx, 1);
    next.splice(target, 0, item!);
    onUpdate({ metrics: next });
  }

  const orderedMetrics = [
    ...hud.metrics,
    ...ALL_STATISTIC_METRICS.filter((m) => !hud.metrics.includes(m)),
  ];

  return (
    <section
      role="group"
      aria-label={`Statistics panel ${index + 1}`}
      className="space-y-4 rounded-md border border-border p-3"
    >
      <div className="flex items-center justify-between">
        <h3 className="font-semibold text-ink">Statistics panel {index + 1}</h3>
        {canRemove ? (
          <button
            type="button"
            aria-label={`Remove statistics panel ${index + 1}`}
            onClick={onRemove}
            className="rounded px-1.5 py-0.5 text-ink-muted hover:bg-elevated hover:text-ink"
          >
            Remove
          </button>
        ) : null}
      </div>
      <label className="flex items-center justify-between cursor-pointer">
        <span className="font-medium text-ink">Enable statistics HUD</span>
        <input
          type="checkbox"
          checked={hud.enabled}
          onChange={(e) => onUpdate({ enabled: e.currentTarget.checked })}
          className="accent-sky-accent"
        />
      </label>

      <label className="flex items-center justify-between cursor-pointer">
        <span className="text-ink">Auto-avoid route collision</span>
        <input
          type="checkbox"
          checked={hud.collision_avoidance}
          onChange={(e) => onUpdate({ collision_avoidance: e.currentTarget.checked })}
          className="accent-sky-accent"
        />
      </label>

      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1">
          <span className="block font-medium text-ink-muted">Position</span>
          <select
            value={hud.position}
            onChange={(e) =>
              onUpdate({ position: e.currentTarget.value as PanelPosition })
            }
            className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
          >
            {(["top", "bottom", "left", "right"] as const).map((position) => (
              <option key={position} value={position} disabled={takenPositions.includes(position)}>
                {position.charAt(0).toUpperCase() + position.slice(1)}
              </option>
            ))}
          </select>
        </label>

        <label className="block space-y-1">
          <span className="block font-medium text-ink-muted">IANA timezone</span>
          <input
            list="iana-timezones"
            value={hud.time_zone}
            onChange={(e) => onUpdate({ time_zone: e.currentTarget.value || "UTC" })}
            className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
          />
        </label>
      </div>

      {hud.position === "top" || hud.position === "bottom" ? (
        <div className="space-y-2">
          <label className="flex items-center justify-between cursor-pointer">
            <span className="text-ink">Elevation Chart</span>
            <input
              type="checkbox"
              checked={hud.elevation_chart}
              onChange={(e) => onUpdate({ elevation_chart: e.currentTarget.checked })}
              className="accent-sky-accent"
            />
          </label>
          {hud.elevation_chart ? (
            <>
              <label className="block space-y-1">
                <span className="block font-medium text-ink-muted">Chart side</span>
                <select
                  aria-label="Chart side"
                  value={hud.elevation_chart_side}
                  onChange={(e) =>
                    onUpdate({ elevation_chart_side: e.currentTarget.value as ElevationChartSide })
                  }
                  className="w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-xs text-ink focus:border-sky-accent focus:outline-none"
                >
                  <option value="left">Left</option>
                  <option value="right">Right</option>
                </select>
              </label>
              <OverlayScaleSlider
                caption="Chart size"
                label="Chart size"
                value={hud.elevation_chart_scale}
                onChange={(value) => onUpdate({ elevation_chart_scale: value })}
              />
            </>
          ) : null}
        </div>
      ) : null}

      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1">
          <div className="flex justify-between text-ink-muted">
            <span>Text size</span>
            <span className="tabular-telemetry text-ink">{hud.text_size}px</span>
          </div>
          <input
            type="range"
            min={12}
            max={72}
            value={hud.text_size}
            onChange={(e) => onUpdate({ text_size: Number(e.currentTarget.value) })}
            className="w-full accent-sky-accent"
          />
        </label>

        <label className="block space-y-1">
          <div className="flex justify-between text-ink-muted">
            <span>Scale</span>
            <span className="tabular-telemetry text-ink">{hud.scale.toFixed(1)}×</span>
          </div>
          <input
            type="range"
            min={0.5}
            max={2.0}
            step={0.1}
            value={hud.scale}
            onChange={(e) => onUpdate({ scale: Number(e.currentTarget.value) })}
            className="w-full accent-sky-accent"
          />
        </label>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1">
          <span className="block font-medium text-ink-muted">Text color</span>
          <div className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2 py-1">
            <input
              type="color"
              value={hud.text_color}
              onChange={(e) => onUpdate({ text_color: e.currentTarget.value })}
              className="h-5 w-6 cursor-pointer border-0 bg-transparent p-0"
            />
            <span className="tabular-telemetry text-[11px]">{hud.text_color}</span>
          </div>
        </label>

        <label className="block space-y-1">
          <span className="block font-medium text-ink-muted">Panel color</span>
          <div className="flex items-center gap-2 rounded-md border border-border bg-elevated px-2 py-1">
            <input
              type="color"
              value={hud.background_color}
              onChange={(e) => onUpdate({ background_color: e.currentTarget.value })}
              className="h-5 w-6 cursor-pointer border-0 bg-transparent p-0"
            />
            <span className="tabular-telemetry text-[11px]">{hud.background_color}</span>
          </div>
        </label>
      </div>

      <label className="block space-y-1">
        <div className="flex justify-between text-ink-muted">
          <span>Background opacity</span>
          <span className="tabular-telemetry text-ink">
            {Math.round(hud.background_opacity * 100)}%
          </span>
        </div>
        <input
          type="range"
          min={0}
          max={1}
          step={0.05}
          value={hud.background_opacity}
          onChange={(e) =>
            onUpdate({ background_opacity: Number(e.currentTarget.value) })
          }
          className="w-full accent-sky-accent"
        />
      </label>

      <div className="space-y-1.5 border-t border-border pt-3">
        <span className="block font-medium text-ink-muted">
          Metrics (toggle &amp; reorder)
        </span>
        {showWeatherStatus ? (
          <WeatherStatusLine view={weatherSync} stages={weatherStages} />
        ) : null}
        <ul className="space-y-1">
          {orderedMetrics.map((metric) => {
            const enabled = hud.metrics.includes(metric);
            const activeIdx = hud.metrics.indexOf(metric);
            return (
              <li
                key={metric}
                className="flex items-center justify-between rounded border border-border bg-canvas/60 px-2.5 py-1.5"
              >
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={enabled}
                    disabled={weatherUnavailable && !enabled && isWeatherStatisticMetric(metric)}
                    onChange={() => toggleMetric(metric)}
                    className="accent-sky-accent"
                  />
                  <span className={enabled ? "text-ink" : "text-ink-muted"}>
                    {METRIC_LABELS[metric]}
                  </span>
                </label>

                {enabled ? (
                  <div className="flex items-center gap-0.5">
                    <button
                      type="button"
                      aria-label={`Move ${METRIC_LABELS[metric]} up`}
                      disabled={activeIdx === 0}
                      onClick={() => moveMetric(metric, -1)}
                      className="rounded p-0.5 text-ink-muted hover:bg-elevated hover:text-ink disabled:opacity-30"
                    >
                      <ArrowUp className="h-3 w-3" aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Move ${METRIC_LABELS[metric]} down`}
                      disabled={activeIdx === hud.metrics.length - 1}
                      onClick={() => moveMetric(metric, 1)}
                      className="rounded p-0.5 text-ink-muted hover:bg-elevated hover:text-ink disabled:opacity-30"
                    >
                      <ArrowDown className="h-3 w-3" aria-hidden="true" />
                    </button>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}
