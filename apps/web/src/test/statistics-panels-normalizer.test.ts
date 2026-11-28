import { describe, expect, it } from "vitest";

import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  normalizeRenderSpecV2,
} from "../lib/api/types";

describe("normalizeRenderSpecV2 statistics panels", () => {
  it("defaults a new spec to one top panel", () => {
    const spec = createDefaultRenderSpecV2();
    expect(spec.statistics_panels.map((panel) => panel.position)).toEqual(["top"]);
    expect(normalizeRenderSpecV2(null).statistics_panels).toHaveLength(1);
  });

  it("upgrades a stored statistics_panel into a one-element list", () => {
    const spec = normalizeRenderSpecV2({
      version: 2,
      statistics_panel: { position: "bottom", metrics: ["speed"], time_zone: "Europe/Warsaw" },
    });
    expect(spec.statistics_panels).toHaveLength(1);
    expect(spec.statistics_panels[0]).toMatchObject({
      position: "bottom",
      metrics: ["speed"],
      time_zone: "Europe/Warsaw",
    });
    expect("statistics_panel" in spec).toBe(false);
  });

  it("prefers statistics_panels over a legacy statistics_panel", () => {
    const spec = normalizeRenderSpecV2({
      statistics_panel: { position: "bottom" },
      statistics_panels: [{ ...createDefaultStatisticsPanelConfig(), position: "left" }],
    });
    expect(spec.statistics_panels.map((panel) => panel.position)).toEqual(["left"]);
  });

  it("upgrades the legacy panel when statistics_panels is null", () => {
    const spec = normalizeRenderSpecV2({
      statistics_panels: null,
      statistics_panel: { position: "bottom" },
    } as never);
    expect(spec.statistics_panels.map((panel) => panel.position)).toEqual(["bottom"]);
  });

  it("keeps two panels in order", () => {
    const top = createDefaultStatisticsPanelConfig();
    const bottom = { ...createDefaultStatisticsPanelConfig(), position: "bottom" as const };
    const spec = normalizeRenderSpecV2({ statistics_panels: [bottom, top] });
    expect(spec.statistics_panels.map((panel) => panel.position)).toEqual(["bottom", "top"]);
  });

  it("limits panels to two and drops repeated positions", () => {
    const top = createDefaultStatisticsPanelConfig();
    const spec = normalizeRenderSpecV2({
      statistics_panels: [
        top,
        { ...top, metrics: ["speed"] },
        { ...top, position: "bottom" },
        { ...top, position: "left" },
      ],
    });
    expect(spec.statistics_panels.map((panel) => panel.position)).toEqual(["top", "bottom"]);
    expect(spec.statistics_panels[0]!.metrics).not.toEqual(["speed"]);
  });

  it("falls back to one default panel for an empty or invalid list", () => {
    for (const raw of [[], "x", null]) {
      const spec = normalizeRenderSpecV2({ statistics_panels: raw as never });
      expect(spec.statistics_panels).toEqual([createDefaultStatisticsPanelConfig()]);
    }
  });

  it("normalizes each panel's metrics and collision flag", () => {
    const spec = normalizeRenderSpecV2({
      statistics_panels: [
        { position: "top", metrics: ["nope"], collision_avoidance: "yes" } as never,
        { position: "bottom", metrics: ["speed", "bogus"] } as never,
      ],
    });
    expect(spec.statistics_panels[0]!.metrics).toEqual(createDefaultStatisticsPanelConfig().metrics);
    expect(spec.statistics_panels[0]!.collision_avoidance).toBe(true);
    expect(spec.statistics_panels[1]!.metrics).toEqual(["speed"]);
  });
});
