/** Inspector HUD tab: statistics panels list and overlay toggles. */
import type {
  ChapterCardPosition,
  RenderSpecV2,
  StatisticsPanelConfig,
} from "../../../lib/api/types";
import {
  MAX_STATISTICS_PANELS,
  createDefaultStatisticsPanelConfig,
  panelCanHoldElevationChart,
  panelUsesWeatherMetric,
} from "../../../lib/api/types";
import type { WeatherSyncViewState } from "../../../lib/query/useWeatherSync";
import { OverlayScaleSlider } from "./OverlayScaleSlider";
import { StatisticsPanelSection } from "./StatisticsPanelSection";

const CHAPTER_CARD_POSITIONS: { id: ChapterCardPosition; label: string }[] = [
  { id: "top", label: "Top" },
  { id: "bottom", label: "Bottom" },
];

const COMMON_TIMEZONES = [
  "UTC",
  "Europe/Berlin",
  "Europe/Rome",
  "Europe/Zurich",
  "Europe/London",
  "America/New_York",
  "America/Denver",
  "America/Los_Angeles",
  "Asia/Tokyo",
  "Australia/Sydney",
] as const;

export interface HudSectionProps {
  spec: RenderSpecV2;
  weatherStages: readonly { id: string; name: string }[];
  weatherSync: WeatherSyncViewState;
  onUpdateSpec: (patch: Partial<RenderSpecV2>, coalesceKey?: string | null) => void;
  onUpdateHud: (index: number, patch: Partial<StatisticsPanelConfig>) => void;
}

export function HudSection({
  spec,
  weatherStages,
  weatherSync,
  onUpdateSpec,
  onUpdateHud,
}: HudSectionProps) {
  const firstWeatherPanel = spec.statistics_panels.findIndex(panelUsesWeatherMetric);
  const weatherUnavailable =
    weatherSync.syncState !== undefined && !weatherSync.syncState.weather_available;
  const weatherStatusPanelIndex =
    firstWeatherPanel >= 0 ? firstWeatherPanel : weatherUnavailable ? 0 : -1;

  function handleUpdatePanel(index: number, patch: Partial<StatisticsPanelConfig>) {
    const movesToSide = patch.position !== undefined && !panelCanHoldElevationChart(patch.position);
    if (patch.elevation_chart !== true && !movesToSide) {
      onUpdateHud(index, patch);
      return;
    }
    onUpdateSpec({
      statistics_panels: spec.statistics_panels.map((panel, other) => {
        if (other === index) return { ...panel, ...patch, ...(movesToSide ? { elevation_chart: false } : {}) };
        return patch.elevation_chart === true && panel.elevation_chart
          ? { ...panel, elevation_chart: false }
          : panel;
      }),
    });
  }

  function handleAddPanel() {
    if (spec.statistics_panels.length >= MAX_STATISTICS_PANELS) return;
    const used = new Set(spec.statistics_panels.map((panel) => panel.position));
    const position = (["bottom", "top", "left", "right"] as const).find((p) => !used.has(p));
    if (!position) return;
    onUpdateSpec({
      statistics_panels: [
        ...spec.statistics_panels,
        { ...createDefaultStatisticsPanelConfig(), position },
      ],
    });
  }

  function handleRemovePanel(index: number) {
    if (spec.statistics_panels.length <= 1) return;
    onUpdateSpec({ statistics_panels: spec.statistics_panels.filter((_, i) => i !== index) });
  }

  return (
    <div className="space-y-4">
      <datalist id="iana-timezones">
        {COMMON_TIMEZONES.map((tz) => (
          <option key={tz} value={tz} />
        ))}
      </datalist>
      {spec.statistics_panels.map((panel, index) => (
        <StatisticsPanelSection
          key={index}
          index={index}
          hud={panel}
          takenPositions={spec.statistics_panels
            .filter((_, other) => other !== index)
            .map((other) => other.position)}
          canRemove={spec.statistics_panels.length > 1}
          weatherStages={weatherStages}
          weatherSync={weatherSync}
          showWeatherStatus={index === weatherStatusPanelIndex}
          onUpdate={(patch) => handleUpdatePanel(index, patch)}
          onRemove={() => handleRemovePanel(index)}
        />
      ))}
      {spec.statistics_panels.length < MAX_STATISTICS_PANELS ? (
        <button
          type="button"
          onClick={handleAddPanel}
          className="w-full rounded-md border border-dashed border-border px-2.5 py-2 text-xs font-medium text-ink-muted hover:border-sky-accent hover:text-ink"
        >
          Add statistics panel
        </button>
      ) : null}
      <section
        role="group"
        aria-label="Overlays"
        className="space-y-2 rounded-md border border-border p-3 text-xs"
      >
        <h3 className="font-semibold text-ink">Overlays</h3>

        <label className="flex items-center justify-between cursor-pointer">
          <span className="text-ink">Stage Chapter Card</span>
          <input
            type="checkbox"
            checked={spec.show_chapter_cards}
            onChange={(e) => onUpdateSpec({ show_chapter_cards: e.currentTarget.checked })}
            className="accent-sky-accent"
          />
        </label>
        {spec.show_chapter_cards ? (
          <>
            <div className="space-y-1.5">
              <span className="block font-medium text-ink-muted">Position</span>
              <div className="grid grid-cols-2 gap-1.5" role="group" aria-label="Stage Chapter Card position">
                {CHAPTER_CARD_POSITIONS.map((position) => {
                  const active = spec.chapter_card_position === position.id;
                  return (
                    <button
                      key={position.id}
                      type="button"
                      aria-pressed={active}
                      onClick={() => onUpdateSpec({ chapter_card_position: position.id })}
                      className={`rounded-md border px-2 py-1.5 text-[11px] font-semibold transition-colors ${
                        active
                          ? "border-sky-accent bg-sky-accent/15 text-ink"
                          : "border-border bg-elevated/60 text-ink-muted hover:text-ink"
                      }`}
                    >
                      {position.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <OverlayScaleSlider
              label="Stage Chapter Card scale"
              value={spec.chapter_card_scale}
              onChange={(value) => onUpdateSpec({ chapter_card_scale: value })}
            />
          </>
        ) : null}

        <label className="flex items-center justify-between cursor-pointer">
          <span className="text-ink">Trip finale poster</span>
          <input
            type="checkbox"
            checked={spec.show_finale_poster}
            onChange={(e) => onUpdateSpec({ show_finale_poster: e.currentTarget.checked })}
            className="accent-sky-accent"
          />
        </label>
      </section>
    </div>
  );
}
