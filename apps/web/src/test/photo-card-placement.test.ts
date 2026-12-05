import { describe, expect, it } from "vitest";
import {
  RESOLUTION_PRESETS,
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type PhotoCardPosition,
  type PhotoCardStyle,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import {
  estimatePhotoCardSize,
  projectLngLatToScreen,
  rectsIntersect,
  solveStageLayout,
  type HudPlacement,
  type Rect,
} from "../lib/geo/layout";
import { evaluateTimeline } from "../lib/geo/timeline";
import {
  FIRST_PANEL_METRICS,
  SCENARIO_STAGE,
  SECOND_PANEL_METRICS,
  SHORT_MAP_CREDITS,
  frameOf,
} from "./overlay-layout-scenarios";

const EXPLICIT_POSITIONS: readonly Exclude<PhotoCardPosition, "auto">[] = [
  "top-left",
  "top-center",
  "top-right",
  "bottom-left",
  "bottom-center",
  "bottom-right",
];
const SCALES = [0.75, 1, 1.25, 1.75] as const;
const STYLES: readonly Exclude<PhotoCardStyle, "cinematic_stop">[] = [
  "corner",
  "polaroid",
  "cinematic",
];

type HudConfigName = "top" | "bottom" | "left" | "right" | "top+bottom" | "chart";
const HUD_CONFIGS: readonly HudConfigName[] = [
  "top",
  "bottom",
  "left",
  "right",
  "top+bottom",
  "chart",
];

function pointToRectMinDistSq(px: number, py: number, rect: Rect): number {
  const dx = px < rect.x ? rect.x - px : px > rect.x + rect.width ? px - (rect.x + rect.width) : 0;
  const dy = py < rect.y ? rect.y - py : py > rect.y + rect.height ? py - (rect.y + rect.height) : 0;
  return dx * dx + dy * dy;
}

function makeHudPanel(position: PanelPosition, metrics = FIRST_PANEL_METRICS, chart = false): StatisticsPanelConfig {
  const panel = createDefaultStatisticsPanelConfig();
  panel.position = position;
  panel.metrics = metrics;
  panel.elevation_chart = chart;
  return panel;
}

function panelsForConfig(config: HudConfigName): StatisticsPanelConfig[] {
  if (config === "top+bottom") {
    return [makeHudPanel("top", FIRST_PANEL_METRICS), makeHudPanel("bottom", SECOND_PANEL_METRICS)];
  }
  if (config === "chart") {
    return [makeHudPanel("bottom", FIRST_PANEL_METRICS, true)];
  }
  return [makeHudPanel(config, FIRST_PANEL_METRICS)];
}

describe("photo card size and explicit placement", () => {
  it("keeps photo card inside frame, collision-free, and within HUD bands across presets and configs", () => {
    const overlayVariants = [
      { legend: false, chapter: false, watermark: false, credits: undefined },
      { legend: true, chapter: true, watermark: true, credits: SHORT_MAP_CREDITS },
    ] as const;

    for (const preset of RESOLUTION_PRESETS) {
      const { width, height } = frameOf(preset);
      for (const hudConfig of HUD_CONFIGS) {
        for (const position of EXPLICIT_POSITIONS) {
          for (const scale of SCALES) {
            for (const style of STYLES) {
              for (const overlays of overlayVariants) {
                const spec = createDefaultRenderSpecV2();
                spec.camera_mode = "fit-track";
                spec.photo_card_style = style;
                spec.photo_card_position = position;
                spec.photo_card_scale = scale;
                spec.statistics_panels = panelsForConfig(hudConfig);
                spec.show_chapter_cards = overlays.chapter;
                if (overlays.legend) spec.color_by = "speed";

                const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
                const layout = solveStageLayout({
                  stages: [SCENARIO_STAGE],
                  spec,
                  evaluated,
                  viewportW: width,
                  viewportH: height,
                  isPreview: overlays.watermark,
                  hasActivePhoto: true,
                  hasActiveChapterCard: overlays.chapter,
                  mapCredits: overlays.credits,
                });

                expect(layout.photoCard).not.toBeNull();
                const photo = layout.photoCard!;
                expect(photo.scale).toBeLessThanOrEqual(scale);
                expect(photo.rect.x).toBeGreaterThanOrEqual(12);
                expect(photo.rect.y).toBeGreaterThanOrEqual(12);
                expect(photo.rect.x + photo.rect.width).toBeLessThanOrEqual(width - 12);
                expect(photo.rect.y + photo.rect.height).toBeLessThanOrEqual(height - 12);

                const activeHuds = layout.huds.filter((hud): hud is HudPlacement => hud !== null);
                for (const hud of activeHuds) {
                  expect(rectsIntersect(photo.rect, hud.rect)).toBe(false);
                  if (hud.slot.startsWith("top")) {
                    expect(photo.rect.y).toBeGreaterThanOrEqual(hud.rect.y + hud.rect.height + 12);
                  }
                  if (hud.slot.startsWith("bottom")) {
                    expect(photo.rect.y + photo.rect.height).toBeLessThanOrEqual(hud.rect.y - 12);
                  }
                }
                if (layout.colorLegend) {
                  expect(rectsIntersect(photo.rect, layout.colorLegend.rect)).toBe(false);
                }
                if (layout.watermarkRect) {
                  expect(rectsIntersect(photo.rect, layout.watermarkRect)).toBe(false);
                }
                if (layout.mapCreditRect) {
                  expect(rectsIntersect(photo.rect, layout.mapCreditRect)).toBe(false);
                }
              }
            }
          }
        }
      }
    }
  }, 60_000);

  it("avoids marker by at least 40px across a 40px sweep in fit-track mode via markerScreen", () => {
    const width = 1280;
    const height = 720;
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.photo_card_style = "corner";
    spec.photo_card_scale = 1.25;
    spec.statistics_panels = [makeHudPanel("top")];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);

    for (const position of EXPLICIT_POSITIONS) {
      spec.photo_card_position = position;
      for (let mx = 40; mx < width; mx += 40) {
        for (let my = 40; my < height; my += 40) {
          const layout = solveStageLayout({
            stages: [SCENARIO_STAGE],
            spec,
            evaluated,
            viewportW: width,
            viewportH: height,
            isPreview: false,
            hasActivePhoto: true,
            markerScreen: { x: mx, y: my },
          });
          const photo = layout.photoCard!;
          const distSq = pointToRectMinDistSq(mx, my, photo.rect);
          expect(distSq).toBeGreaterThanOrEqual(40 * 40 - 1e-6);
        }
      }
    }
  });

  it("avoids marker by at least 40px in follow-marker mode via followCamera", () => {
    const width = 1280;
    const height = 720;
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "follow-marker";
    spec.photo_card_style = "corner";
    spec.photo_card_scale = 1.25;
    spec.statistics_panels = [makeHudPanel("top")];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
    const [markerLon, markerLat] = evaluated.markerPosition;

    const offsets: Array<[number, number]> = [
      [0, 0],
      [-0.08, -0.04],
      [0.08, -0.04],
      [-0.08, 0.04],
      [0.08, 0.04],
      [0, -0.06],
      [0, 0.06],
    ];

    for (const position of EXPLICIT_POSITIONS) {
      spec.photo_card_position = position;
      for (const [dLon, dLat] of offsets) {
        const followCamera = {
          center: [markerLon + dLon, markerLat + dLat] as [number, number],
          zoom: 11,
          pitch: 20,
          bearing: 0,
        };
        const layout = solveStageLayout({
          stages: [SCENARIO_STAGE],
          spec,
          evaluated,
          viewportW: width,
          viewportH: height,
          isPreview: false,
          hasActivePhoto: true,
          followCamera,
        });
        const scr = projectLngLatToScreen(
          evaluated.markerPosition,
          followCamera.center,
          followCamera.zoom,
          followCamera.pitch,
          followCamera.bearing,
          width,
          height,
          layout.followPadding,
        );
        if (scr.visible) {
          const distSq = pointToRectMinDistSq(scr.x, scr.y, layout.photoCard!.rect);
          expect(distSq).toBeGreaterThanOrEqual(40 * 40 - 1e-6);
        }
      }
    }
  });

  it("places the card at its exact nominal anchor when the marker is far away", () => {
    const width = 1280;
    const height = 720;
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.photo_card_style = "corner";
    spec.photo_card_scale = 1.25;
    spec.statistics_panels = [];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
    const card = estimatePhotoCardSize(width, height, "corner", 1, 1.25);

    const expectedAnchors: Record<Exclude<PhotoCardPosition, "auto">, { x: number; y: number }> = {
      "top-left": { x: 12, y: 12 },
      "top-center": { x: Math.round((width - card.width) / 2), y: 12 },
      "top-right": { x: width - 12 - card.width, y: 12 },
      "bottom-left": { x: 12, y: height - 12 - card.height },
      "bottom-center": { x: Math.round((width - card.width) / 2), y: height - 12 - card.height },
      "bottom-right": { x: width - 12 - card.width, y: height - 12 - card.height },
    };

    for (const position of EXPLICIT_POSITIONS) {
      spec.photo_card_position = position;
      const farMarker = position.startsWith("top")
        ? { x: Math.round(width / 2), y: height - 20 }
        : { x: Math.round(width / 2), y: 20 };
      const layout = solveStageLayout({
        stages: [SCENARIO_STAGE],
        spec,
        evaluated,
        viewportW: width,
        viewportH: height,
        isPreview: false,
        hasActivePhoto: true,
        markerScreen: farMarker,
      });

      expect(layout.photoCard?.rect).toEqual({
        x: expectedAnchors[position].x,
        y: expectedAnchors[position].y,
        width: card.width,
        height: card.height,
      });
      expect(layout.photoCard?.scale).toBe(1.25);
    }
  });

  it("keeps a top-center card hit by the marker in the top half by sliding horizontally", () => {
    const width = 1280;
    const height = 720;
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.photo_card_style = "corner";
    spec.photo_card_position = "top-center";
    spec.photo_card_scale = 1.0;
    spec.statistics_panels = [];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);

    const layout = solveStageLayout({
      stages: [SCENARIO_STAGE],
      spec,
      evaluated,
      viewportW: width,
      viewportH: height,
      isPreview: false,
      hasActivePhoto: true,
      markerScreen: { x: 640, y: 80 },
    });

    const rect = layout.photoCard!.rect;
    expect(rect.y + rect.height / 2).toBeLessThan(height / 2);
    expect(pointToRectMinDistSq(640, 80, rect)).toBeGreaterThanOrEqual(40 * 40 - 1e-6);
  });

  it("produces deep-equal output for identical inputs", () => {
    const spec = createDefaultRenderSpecV2();
    spec.camera_mode = "fit-track";
    spec.photo_card_style = "polaroid";
    spec.photo_card_position = "top-right";
    spec.photo_card_scale = 1.35;
    spec.statistics_panels = [makeHudPanel("top"), makeHudPanel("bottom", SECOND_PANEL_METRICS)];
    const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
    const input = {
      stages: [SCENARIO_STAGE],
      spec,
      evaluated,
      viewportW: 1280,
      viewportH: 720,
      isPreview: true,
      hasActivePhoto: true,
      hasActiveChapterCard: true,
      mapCredits: SHORT_MAP_CREDITS,
      markerScreen: { x: 1120, y: 180 },
    };

    const first = solveStageLayout(input);
    const second = solveStageLayout(input);
    expect(second).toEqual(first);
  });
});
