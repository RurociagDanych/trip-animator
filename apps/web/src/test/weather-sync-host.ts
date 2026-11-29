import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render } from "@testing-library/react";
import { createElement, StrictMode, useState } from "react";
import { vi } from "vitest";
import { InspectorPanel } from "../components/editor/InspectorPanel";
import {
  type ActivityWeatherOut,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type StageWeatherOut,
  type StatisticMetric,
  usesWeatherMetric,
  type WeatherStageState,
  type WeatherSyncOut,
  type WeatherSyncStateOut,
} from "../lib/api/types";
import { useWeatherSync } from "../lib/query/useWeatherSync";
import { weatherQueryKey } from "../lib/query/weather-queries";

export const STAGES = [
  { id: "s-1", name: "Fictional Meridian Stage" },
  { id: "s-2", name: "Second Fictional Stage" },
  { id: "s-3", name: "Third Fictional Stage" },
];

export function makeSync(patch: Partial<WeatherSyncOut> = {}): WeatherSyncOut {
  return {
    id: "sync-1",
    project_id: "proj-1",
    status: "queued",
    stages_total: 3,
    stages_done: 0,
    skipped_stage_ids: [],
    error_code: null,
    created_at: "2040-07-01T08:00:00Z",
    started_at: null,
    finished_at: null,
    ...patch,
  };
}

export function syncState(sync: WeatherSyncOut | null, available = true): WeatherSyncStateOut {
  return { weather_available: available, sync };
}

export function weatherStage(stageId: string, state: WeatherStageState): StageWeatherOut {
  return {
    stage_id: stageId,
    state,
    skip_reason: null,
    samples:
      state === "ready"
        ? [
            {
              hour_utc: "2040-07-01T08:00:00Z",
              temperature_c: 12,
              wind_speed_kmh: 10,
              wind_direction_deg: 90,
              precipitation_mm: 0,
              condition: "Clear",
              icon: "clear-day",
              provider: "visual-crossing",
            },
          ]
        : [],
  };
}

export function weatherOf(state: WeatherStageState): ActivityWeatherOut {
  return { project_id: "proj-1", stages: STAGES.map((stage) => weatherStage(stage.id, state)) };
}

export const EMPTY_WEATHER: ActivityWeatherOut = { project_id: "proj-1", stages: [] };
export const NEEDS_SYNC_WEATHER = weatherOf("needs_sync");
export const READY_WEATHER = weatherOf("ready");

interface HostProps {
  metrics: StatisticMetric[];
  secondMetrics?: StatisticMetric[];
  stagesKey: string;
  section: "hud" | "camera";
}

function Host({ metrics: initialMetrics, secondMetrics, stagesKey, section }: HostProps) {
  const [metrics, setMetrics] = useState<StatisticMetric[]>(initialMetrics);
  const base = createDefaultRenderSpecV2();
  const spec = {
    ...base,
    statistics_panels: [
      ...base.statistics_panels.map((panel, index) =>
        index === 0 ? { ...panel, metrics } : panel,
      ),
      ...(secondMetrics
        ? [{ ...createDefaultStatisticsPanelConfig(), position: "bottom" as const, metrics: secondMetrics }]
        : []),
    ],
  };
  const { viewState } = useWeatherSync("proj-1", true, {
    weatherSelected: usesWeatherMetric(spec.statistics_panels),
    stagesKey,
  });
  return createElement(InspectorPanel, {
    projectId: "proj-1",
    section,
    spec,
    stageCount: STAGES.length,
    weatherStages: STAGES,
    weatherSync: viewState,
    onSelectSection: vi.fn(),
    onUpdateSpec: vi.fn(),
    onUpdateHud: (_index, patch) => {
      if (patch.metrics) {
        setMetrics(patch.metrics);
      }
    },
    onFlushSave: vi.fn(async () => true),
  });
}

interface RenderOptions {
  metrics?: StatisticMetric[];
  secondMetrics?: StatisticMetric[];
  strict?: boolean;
}

/** Renders the HUD tab with the editor page's weather hook, as EditorPage wires them. */
export function renderHud({
  metrics = ["speed"],
  secondMetrics,
  strict = false,
}: RenderOptions = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const tree = (props: Partial<HostProps> = {}) => {
    const host = createElement(
      QueryClientProvider,
      { client },
      createElement(Host, { metrics, secondMetrics, stagesKey: "v1", section: "hud", ...props }),
    );
    return strict ? createElement(StrictMode, null, host) : host;
  };
  const view = render(tree());
  return {
    client,
    ...view,
    update: (props: Partial<HostProps>) => view.rerender(tree(props)),
    invalidateWeather: () =>
      act(async () => {
        await client.invalidateQueries({ queryKey: weatherQueryKey("proj-1") });
      }),
  };
}

export async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
