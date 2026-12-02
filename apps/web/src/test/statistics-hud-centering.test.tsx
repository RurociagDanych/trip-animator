import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { StatisticsHud } from "../components/stage/StatisticsHud";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type StatisticsPanelConfig,
} from "../lib/api/types";
import { solveStageLayout } from "../lib/geo/layout";
import { evaluateTimeline } from "../lib/geo/timeline";
import { SCENARIO_STAGE } from "./overlay-layout-scenarios";

const FRAMES: [number, number][] = [
  [1920, 1080],
  [1280, 720],
  [1080, 1920],
  [720, 1280],
];
const BOX_PX = 500;

/** Centre of the drawn box along one axis, from left/top, the translate and the transform origin. */
function drawnCentre(box: HTMLElement, axis: "x" | "y"): number {
  const style = box.style;
  const transform = style.transform;
  const translate = new RegExp(`translate${axis.toUpperCase()}\\((-?[\\d.]+)%\\)`).exec(transform);
  const scale = Number(/scale\(([\d.]+)\)/.exec(transform)![1]);
  const [originX, originY] = style.transformOrigin.split(" ");
  const origin = axis === "x" ? originX : originY;
  const originPx = origin === "center" ? BOX_PX / 2 : origin === "left" || origin === "top" ? 0 : BOX_PX;
  const start = Number.parseFloat(axis === "x" ? style.left : style.top);
  const shift = translate ? (Number(translate[1]) / 100) * BOX_PX : 0;
  return start + shift + originPx + scale * (BOX_PX / 2 - originPx);
}

function placeAndRender(config: StatisticsPanelConfig, width: number, height: number) {
  const spec = createDefaultRenderSpecV2();
  spec.statistics_panels = [config];
  const evaluated = evaluateTimeline([SCENARIO_STAGE], spec, 0.5);
  const placement = solveStageLayout({
    stages: [SCENARIO_STAGE],
    spec,
    evaluated,
    viewportW: width,
    viewportH: height,
    isPreview: false,
    hasActivePhoto: false,
  }).huds[0]!;
  render(<StatisticsHud config={config} units="metric" state={evaluated} layoutPlacement={placement} />);
  return { placement, box: screen.getByTestId("statistics-hud") };
}

describe("StatisticsHud centred in its reserved slot", () => {
  const cases: [PanelPosition, string, "x" | "y"][] = [
    ["top", "top-center", "x"],
    ["bottom", "bottom-center", "x"],
    ["left", "left-center", "y"],
    ["right", "right-center", "y"],
  ];

  for (const [position, slot, axis] of cases) {
    for (const [width, height] of FRAMES) {
      it(`draws a ${position} panel without chart centred on its slot at ${width}x${height}`, () => {
        const config = { ...createDefaultStatisticsPanelConfig(), position };
        const { placement, box } = placeAndRender(config, width, height);
        expect(placement.slot).toBe(slot);
        const slotCentre =
          axis === "x" ? placement.rect.x + placement.rect.width / 2 : placement.rect.y + placement.rect.height / 2;
        expect(drawnCentre(box, axis)).toBeCloseTo(slotCentre, 6);
      });
    }
  }
});
