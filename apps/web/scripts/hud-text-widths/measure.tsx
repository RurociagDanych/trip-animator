// Regenerates the panel sizing fixture; run measure.py in the worker image, its Noto fonts set the widths.
import "../../src/styles/app.css";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { StatisticsHud } from "../../src/components/stage/StatisticsHud";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type StatisticMetric,
  type StatisticsPanelConfig,
  type UnitsMode,
} from "../../src/lib/api/types";
import { ACTIVITY_TYPES } from "../../src/components/icons/ActivityIcons";
import { evaluateTimeline, type TimelinePoint, type TimelineStage } from "../../src/lib/geo/timeline";

const ALL: StatisticMetric[] = [
  "date", "time", "trip-day", "elapsed-time", "speed", "elevation", "distance-travelled",
  "distance-remaining", "grade", "hr", "power", "vam", "weather-temperature", "weather-conditions",
  "weather-wind", "weather-precipitation",
];
const ACTIVITIES: string[] = [...ACTIVITY_TYPES];

function point(distM: number, elapsedS: number, tsMs: number): TimelinePoint {
  return {
    lat: 0.2, lon: 0.4, lonUnwrapped: 0.4, elevM: 100, cumDistM: distM, globalDistM: distM, speedMps: 6,
    gradePct: 1, elapsedS, globalElapsedS: elapsedS, tsUtcMs: tsMs, segmentIdx: 0,
  };
}

function contentWidth(el: Element): number {
  const range = document.createRange();
  range.selectNodeContents(el);
  return range.getBoundingClientRect().width;
}

async function run() {
  await document.fonts.ready;
  const host = document.getElementById("root")!;
  const out: Array<Record<string, unknown>> = [];
  const params = new URLSearchParams(location.search);
  const sizes = (params.get("sizes") ?? "").split(",").filter(Boolean).map(Number);
  const textSizes = sizes.length ? sizes : Array.from({ length: 61 }, (_, i) => 12 + i);
  for (const textSize of textSizes) {
    for (const units of ["metric", "imperial"] as UnitsMode[]) {
      for (const month of [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]) {
        for (const activityType of month === 0 ? ACTIVITIES : ["cycling"]) {
          const ts = Date.UTC(2026, month, 28, 23, 58, 58);
          const stage: TimelineStage = {
            id: "s", name: "S", dayIndex: 100, stageOrder: 0, activityType, color: "#38bdf8",
            transition: "none", distanceM: 15_000, elevationGainM: 200, movingSeconds: 1500,
            elapsedSeconds: 1500, hasTimestamps: true, points: [point(0, 0, ts), point(15_000, 1500, ts + 1500_000)],
          } as TimelineStage;
          const spec = createDefaultRenderSpecV2();
          spec.units = units;
          const config: StatisticsPanelConfig = {
            ...createDefaultStatisticsPanelConfig(), position: "bottom", text_size: textSize, scale: 1, metrics: ALL,
          };
          spec.statistics_panels = [config];
          const base = evaluateTimeline([stage], spec, 0.5);
          const rows: Array<Partial<typeof base>> = [
            {
              distanceTravelledM: 9_999_900, distanceRemainingM: 9_999_900, speedMps: 199.9 / 3.6,
              elapsedSeconds: 999 * 3600 + 59 * 60 + 59, elevM: 8848, gradePct: -23.5, hrBpm: 199, watts: 1999,
              vamMPerH: 2999, currentTsUtcMs: ts,
              weather: {
                temperatureC: -40, windSpeedKmh: 199.9, windDirectionDeg: 315, precipitationMm: 99.9,
                condition: "Thunderstorm", icon: "thunder-showers-night",
              },
            },
            {
              elevM: -420, weather: {
                temperatureC: 60, windSpeedKmh: 99.9, windDirectionDeg: 45, precipitationMm: 9.9,
                condition: "Partially cloudy", icon: "partly-cloudy-day",
              },
            },
          ];
          for (const [variant, patch] of rows.entries()) {
            const state = { ...base, ...patch } as typeof base;
            const frame = document.createElement("div");
            frame.style.cssText = "position:relative;width:12000px;height:400px";
            host.appendChild(frame);
            const root = createRoot(frame);
            flushSync(() => root.render(<StatisticsHud config={config} units={units} state={state} />));
            const cells: Record<string, [number, string, number, number]> = {};
            for (const el of frame.querySelectorAll("[data-metric]")) {
              const label = el.children[0] as HTMLElement;
              const value = el.children[1] as HTMLElement;
              cells[el.getAttribute("data-metric")!] = [
                el.getBoundingClientRect().width,
                value.textContent ?? "",
                contentWidth(label),
                contentWidth(value),
              ];
            }
            const chip = frame.querySelector('[data-testid="hud-activity-chip"]');
            out.push({
              textSize, units, month, activityType, variant, cells,
              chip: chip ? chip.getBoundingClientRect().width : null,
              chipText: chip ? chip.textContent : null,
            });
            root.unmount();
            frame.remove();
          }
        }
      }
    }
  }
  const fonts = [getComputedStyle(document.body).fontFamily];
  (window as unknown as { __RESULTS__: unknown }).__RESULTS__ = { fonts, out };
}

void run();
