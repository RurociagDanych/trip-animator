import { Sliders } from "lucide-react";
import type {
  DirectorPreset,
  InvalidRenderSpecValue,
  RenderSpecV2,
  StatisticsPanelConfig,
} from "../../lib/api/types";
import type { MarkedTrailsAvailability } from "../../lib/geo/marked-trails";
import type { WeatherSyncViewState } from "../../lib/query/useWeatherSync";
import type { InspectorSection } from "../../lib/state/editor-store";
import { ExportPanel } from "./ExportPanel";
import { CameraSection } from "./inspector/CameraSection";
import { HudSection } from "./inspector/HudSection";
import { RouteSection } from "./inspector/RouteSection";
import type { LocalExportSource } from "./LocalExportControls";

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
          <RouteSection
            spec={spec}
            markedTrailsAvailability={markedTrailsAvailability}
            onUpdateSpec={onUpdateSpec}
          />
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
