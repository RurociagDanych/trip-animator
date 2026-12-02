import { describe, expect, it } from "vitest";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  normalizeRenderSpecV2,
  type PanelPosition,
} from "../lib/api/types";

type LegacyInput = Parameters<typeof normalizeRenderSpecV2>[0];

function legacySpec(extra: Record<string, unknown>, ...positions: PanelPosition[]): LegacyInput {
  return {
    ...createDefaultRenderSpecV2(),
    statistics_panels: positions.map((position) => ({ ...createDefaultStatisticsPanelConfig(), position })),
    ...extra,
  } as LegacyInput;
}

function chartState(raw: LegacyInput) {
  return normalizeRenderSpecV2(raw).statistics_panels.map((panel) => ({
    position: panel.position,
    chart: panel.elevation_chart,
    scale: panel.elevation_chart_scale,
    side: panel.elevation_chart_side,
  }));
}

describe("panel elevation chart settings", () => {
  it("default to no chart, on the right, at scale 1", () => {
    expect(createDefaultStatisticsPanelConfig()).toMatchObject({
      elevation_chart: false,
      elevation_chart_side: "right",
      elevation_chart_scale: 1,
    });
  });

  it("clamp the scale to 0.5 to 2 and fall back to 1 for bad values", () => {
    const scaleOf = (value: unknown) =>
      normalizeRenderSpecV2({
        statistics_panels: [{ ...createDefaultStatisticsPanelConfig(), elevation_chart_scale: value }],
      } as LegacyInput).statistics_panels[0]!.elevation_chart_scale;
    expect([scaleOf(0.1), scaleOf(9), scaleOf(1.7)]).toEqual([0.5, 2, 1.7]);
    expect([scaleOf("big"), scaleOf(null), scaleOf(Number.NaN)]).toEqual([1, 1, 1]);
  });

  it("fall back to the right side for an unknown side", () => {
    const side = normalizeRenderSpecV2({
      statistics_panels: [{ ...createDefaultStatisticsPanelConfig(), elevation_chart_side: "middle" }],
    } as unknown as LegacyInput).statistics_panels[0]!.elevation_chart_side;
    expect(side).toBe("right");
  });

  it("keep a chart on the left side", () => {
    const side = normalizeRenderSpecV2({
      statistics_panels: [
        { ...createDefaultStatisticsPanelConfig(), elevation_chart: true, elevation_chart_side: "left" },
      ],
    } as LegacyInput).statistics_panels[0]!.elevation_chart_side;
    expect(side).toBe("left");
  });

  it("keep one chart only, in the first panel that holds it", () => {
    const raw = legacySpec({}, "top", "bottom");
    raw!.statistics_panels![0]!.elevation_chart = true;
    raw!.statistics_panels![1]!.elevation_chart = true;
    expect(chartState(raw).map((panel) => panel.chart)).toEqual([true, false]);
  });

  it("drop a chart held by a left or right panel", () => {
    const raw = legacySpec({}, "left", "top");
    raw!.statistics_panels![0]!.elevation_chart = true;
    expect(chartState(raw).map((panel) => panel.chart)).toEqual([false, false]);
  });
});

describe("migration of the floating elevation chart", () => {
  it("moves the chart and its scale into the bottom panel", () => {
    const raw = legacySpec({ elevation_chart_overlay: true, elevation_chart_scale: 1.5 }, "top", "bottom");
    expect(chartState(raw)).toEqual([
      { position: "top", chart: false, scale: 1, side: "right" },
      { position: "bottom", chart: true, scale: 1.5, side: "right" },
    ]);
  });

  it("moves the chart into the first panel when there is no bottom panel", () => {
    const raw = legacySpec({ elevation_chart_overlay: true, elevation_chart_scale: 0.7 }, "top", "left");
    expect(chartState(raw)).toEqual([
      { position: "top", chart: true, scale: 0.7, side: "right" },
      { position: "left", chart: false, scale: 1, side: "right" },
    ]);
  });

  it("moves the chart into the default panel of a spec that has no panels", () => {
    const raw = { elevation_chart_overlay: true, elevation_chart_scale: 2 } as LegacyInput;
    expect(chartState(raw)).toEqual([{ position: "top", chart: true, scale: 2, side: "right" }]);
  });

  it("moves the chart into the panel of the legacy single panel field", () => {
    const raw = {
      elevation_chart_overlay: true,
      statistics_panel: { position: "bottom" },
    } as unknown as LegacyInput;
    expect(chartState(raw)).toEqual([{ position: "bottom", chart: true, scale: 1, side: "right" }]);
  });

  it("skips side panels when it picks the first panel", () => {
    const raw = legacySpec({ elevation_chart_overlay: true }, "left", "top");
    expect(chartState(raw).map((panel) => panel.chart)).toEqual([false, true]);
  });

  it("drops the chart when every panel is on a side", () => {
    const raw = legacySpec({ elevation_chart_overlay: true }, "left", "right");
    expect(chartState(raw).map((panel) => panel.chart)).toEqual([false, false]);
  });

  it("prefers a drawn panel over a disabled bottom panel", () => {
    const raw = legacySpec({ elevation_chart_overlay: true }, "top", "bottom");
    raw!.statistics_panels![1]!.enabled = false;
    expect(chartState(raw).map((panel) => panel.chart)).toEqual([true, false]);
  });

  it.each([
    [[{ position: "bottom", enabled: false }]],
    [[{ position: "top", enabled: false }, { position: "bottom", enabled: false }]],
    [[{ position: "bottom", enabled: false }, { position: "left" }]],
  ])("drops the chart when no top or bottom panel is enabled (%#)", (panels) => {
    const raw = {
      statistics_panels: panels,
      elevation_chart_overlay: true,
      elevation_chart_scale: 1.5,
    } as unknown as LegacyInput;
    expect(chartState(raw).map((panel) => [panel.chart, panel.scale])).toEqual(
      panels.map(() => [false, 1]),
    );
  });

  const emptyMetricsPanelPairs: Array<[Array<Record<string, unknown>>, number]> = [
    [[{ position: "top" }, { position: "bottom", metrics: [] }], 1],
    [[{ position: "top", metrics: [] }, { position: "bottom", enabled: false }], 0],
    [[{ position: "top", metrics: [] }, { position: "bottom", enabled: false, metrics: [] }], 0],
    [[{ position: "bottom", enabled: false }, { position: "top", metrics: [] }], 1],
    [[{ position: "bottom", metrics: [] }, { position: "top" }], 0],
    [[{ position: "bottom", enabled: false, metrics: [] }, { position: "top", metrics: [] }], 1],
  ];
  const emptyMetricsCases = emptyMetricsPanelPairs.flatMap(([panels, holder]) =>
    [undefined, 0.5, 1.7].map((legacyScale) => ({ panels, holder, legacyScale })),
  );

  it.each(emptyMetricsCases)(
    "counts a panel with no metrics as drawn, like the API (%#)",
    ({ panels, holder, legacyScale }) => {
      const raw = {
        statistics_panels: panels,
        elevation_chart_overlay: true,
        ...(legacyScale === undefined ? {} : { elevation_chart_scale: legacyScale }),
      } as unknown as LegacyInput;
      const state = chartState(raw);
      expect(state.map((panel) => panel.chart)).toEqual(panels.map((_, index) => index === holder));
      expect(state[holder]!.scale).toBe(legacyScale ?? 1);
    },
  );

  it("discards the legacy scale while the legacy flag is off", () => {
    const raw = legacySpec({ elevation_chart_overlay: false, elevation_chart_scale: 1.8 }, "bottom");
    expect(chartState(raw)).toEqual([{ position: "bottom", chart: false, scale: 1, side: "right" }]);
  });

  it("leaves a chart that a panel already holds alone", () => {
    const raw = legacySpec({ elevation_chart_overlay: true, elevation_chart_scale: 2 }, "top", "bottom");
    raw!.statistics_panels![0]!.elevation_chart = true;
    raw!.statistics_panels![0]!.elevation_chart_scale = 0.6;
    expect(chartState(raw)).toEqual([
      { position: "top", chart: true, scale: 0.6, side: "right" },
      { position: "bottom", chart: false, scale: 1, side: "right" },
    ]);
  });

  it("clamps a legacy scale outside the bounds on its way into the panel", () => {
    const raw = legacySpec({ elevation_chart_overlay: true, elevation_chart_scale: 9 }, "bottom");
    expect(chartState(raw)[0]!.scale).toBe(2);
  });

  it("removes the legacy fields from the normalized spec", () => {
    const spec = normalizeRenderSpecV2(legacySpec({ elevation_chart_overlay: true }, "bottom"));
    expect(spec).not.toHaveProperty("elevation_chart_overlay");
    expect(spec).not.toHaveProperty("elevation_chart_scale");
  });

  it("is idempotent", () => {
    const once = normalizeRenderSpecV2(legacySpec({ elevation_chart_overlay: true, elevation_chart_scale: 1.5 }, "top", "bottom"));
    expect(normalizeRenderSpecV2(once)).toEqual(once);
  });
});
