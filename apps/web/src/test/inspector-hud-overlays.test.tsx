import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { InspectorPanel } from "../components/editor/InspectorPanel";
import {
  createDefaultRenderSpecV2,
  createDefaultStatisticsPanelConfig,
  type PanelPosition,
  type RenderSpecV2,
} from "../lib/api/types";

const OVERLAY_TOGGLES = [/Stage Chapter Card$/, /Trip finale poster/];

function renderInspector(section: "route" | "hud", spec: RenderSpecV2) {
  const onUpdateSpec = vi.fn();
  const onUpdateHud = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <InspectorPanel
        projectId="proj-1"
        section={section}
        spec={spec}
        stageCount={2}
        onSelectSection={vi.fn()}
        onUpdateSpec={onUpdateSpec}
        onUpdateHud={onUpdateHud}
        onFlushSave={async () => true}
      />
    </QueryClientProvider>,
  );
  return Object.assign(onUpdateSpec, { onUpdateHud });
}

function panelsAt(...positions: PanelPosition[]): RenderSpecV2 {
  const spec = createDefaultRenderSpecV2();
  spec.statistics_panels = positions.map((position) => ({ ...createDefaultStatisticsPanelConfig(), position }));
  return spec;
}

function panelGroup(index: number): HTMLElement {
  return screen.getByRole("group", { name: `Statistics panel ${index + 1}` });
}

describe("Inspector overlay controls", () => {
  it("no longer lists the overlay toggles in the Route tab", () => {
    renderInspector("route", createDefaultRenderSpecV2());
    expect(screen.queryByLabelText(/Elevation mini-chart overlay/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Show stage chapter cards/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Show trip finale poster/i)).not.toBeInTheDocument();
    for (const name of OVERLAY_TOGGLES) {
      expect(screen.queryByRole("checkbox", { name })).not.toBeInTheDocument();
    }
    expect(screen.getByLabelText(/Show climb & summit callouts/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Show transfer arcs/i)).toBeInTheDocument();
  });

  it("lists the two remaining overlay toggles in an Overlays group of the HUD tab", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    const group = screen.getByRole("group", { name: "Overlays" });
    for (const name of OVERLAY_TOGGLES) {
      expect(within(group).getByRole("checkbox", { name })).toBeInTheDocument();
    }
  });

  it("puts statistics panels and the add button before the Overlays group", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    const panel = screen.getByRole("group", { name: "Statistics panel 1" });
    const add = screen.getByRole("button", { name: "Add statistics panel" });
    const overlays = screen.getByRole("group", { name: "Overlays" });
    const before = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(panel.compareDocumentPosition(add) & before).toBeTruthy();
    expect(add.compareDocumentPosition(overlays) & before).toBeTruthy();
  });

  it("orders the overlays Stage Chapter Card, Trip finale poster", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    const group = screen.getByRole("group", { name: "Overlays" });
    const labels = within(group)
      .getAllByRole("checkbox")
      .map((box) => box.closest("label")?.textContent ?? "");
    expect(labels).toEqual(["Stage Chapter Card", "Trip finale poster"]);
  });

  it("has no Elevation Chart toggle or slider in the Overlays group", () => {
    renderInspector("hud", { ...createDefaultRenderSpecV2(), show_chapter_cards: true });
    const group = screen.getByRole("group", { name: "Overlays" });
    expect(within(group).queryByRole("checkbox", { name: /Elevation Chart/ })).not.toBeInTheDocument();
    expect(within(group).queryByRole("slider", { name: /Elevation Chart/ })).not.toBeInTheDocument();
  });

  it("updates the spec from each overlay toggle", () => {
    const onUpdateSpec = renderInspector("hud", createDefaultRenderSpecV2());
    fireEvent.click(screen.getByRole("checkbox", { name: /Stage Chapter Card$/ }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ show_chapter_cards: true });
    fireEvent.click(screen.getByRole("checkbox", { name: /Trip finale poster/ }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ show_finale_poster: true });
  });

  it("shows no scale slider while the overlay toggles are off", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    expect(screen.queryByRole("slider", { name: "Stage Chapter Card scale" })).not.toBeInTheDocument();
  });

  it("shows the Stage Chapter Card slider only when its toggle is on", () => {
    const spec = { ...createDefaultRenderSpecV2(), show_chapter_cards: true, chapter_card_scale: 1.3 };
    const onUpdateSpec = renderInspector("hud", spec);
    const slider = screen.getByRole("slider", { name: "Stage Chapter Card scale" });
    expect(slider).toHaveValue("1.3");
    expect(within(screen.getByRole("group", { name: "Overlays" })).getByText("1.3×")).toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "0.7" } });
    expect(onUpdateSpec).toHaveBeenCalledWith({ chapter_card_scale: 0.7 });
  });

  it("shows no chapter card position control while the card toggle is off", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    expect(screen.queryByRole("group", { name: "Stage Chapter Card position" })).not.toBeInTheDocument();
  });

  it("shows the chapter card position control below the toggle when the card is on", () => {
    const spec = { ...createDefaultRenderSpecV2(), show_chapter_cards: true };
    renderInspector("hud", spec);
    const group = within(screen.getByRole("group", { name: "Overlays" }));
    const toggle = group.getByRole("checkbox", { name: /Stage Chapter Card$/ });
    const position = group.getByRole("group", { name: "Stage Chapter Card position" });
    expect(toggle.compareDocumentPosition(position) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(position).getByRole("button", { name: "Bottom" })).toHaveAttribute("aria-pressed", "true");
    expect(within(position).getByRole("button", { name: "Top" })).toHaveAttribute("aria-pressed", "false");
  });

  it("updates chapter_card_position from the Top and Bottom buttons", () => {
    const spec = { ...createDefaultRenderSpecV2(), show_chapter_cards: true };
    const onUpdateSpec = renderInspector("hud", spec);
    const position = within(screen.getByRole("group", { name: "Stage Chapter Card position" }));
    fireEvent.click(position.getByRole("button", { name: "Top" }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ chapter_card_position: "top" });
    fireEvent.click(position.getByRole("button", { name: "Bottom" }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ chapter_card_position: "bottom" });
  });

  it("marks Top as pressed when the spec stores the top edge", () => {
    const spec = { ...createDefaultRenderSpecV2(), show_chapter_cards: true, chapter_card_position: "top" as const };
    renderInspector("hud", spec);
    const position = within(screen.getByRole("group", { name: "Stage Chapter Card position" }));
    expect(position.getByRole("button", { name: "Top" })).toHaveAttribute("aria-pressed", "true");
  });

  it("gives the finale poster no slider", () => {
    renderInspector("hud", { ...createDefaultRenderSpecV2(), show_finale_poster: true });
    const group = screen.getByRole("group", { name: "Overlays" });
    expect(within(group).queryAllByRole("slider")).toHaveLength(0);
  });
});

describe("Inspector Elevation Chart in a Statistics Panel", () => {
  it("offers the chart toggle in a top and a bottom panel only", () => {
    renderInspector("hud", panelsAt("top", "bottom"));
    expect(within(panelGroup(0)).getByRole("checkbox", { name: "Elevation Chart" })).toBeInTheDocument();
    expect(within(panelGroup(1)).getByRole("checkbox", { name: "Elevation Chart" })).toBeInTheDocument();
  });

  it.each(["left", "right"] as const)("hides the chart option in a %s panel", (position) => {
    renderInspector("hud", panelsAt(position));
    expect(screen.queryByRole("checkbox", { name: "Elevation Chart" })).not.toBeInTheDocument();
    expect(screen.queryByRole("slider", { name: "Chart size" })).not.toBeInTheDocument();
  });

  it("shows the side and Chart size controls only while the chart is on", () => {
    renderInspector("hud", panelsAt("top"));
    expect(screen.queryByRole("slider", { name: "Chart size" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Chart side" })).not.toBeInTheDocument();
  });

  it("sets the chart on a panel and clears it from the other panel", () => {
    const spec = panelsAt("top", "bottom");
    spec.statistics_panels[1]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    fireEvent.click(within(panelGroup(0)).getByRole("checkbox", { name: "Elevation Chart" }));
    const [{ statistics_panels }] = onUpdateSpec.mock.calls.at(-1)!;
    expect(statistics_panels.map((panel: { elevation_chart: boolean }) => panel.elevation_chart)).toEqual([
      true,
      false,
    ]);
  });

  it("turns the chart off through the panel update", () => {
    const spec = panelsAt("top");
    spec.statistics_panels[0]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    fireEvent.click(within(panelGroup(0)).getByRole("checkbox", { name: "Elevation Chart" }));
    expect(onUpdateSpec.onUpdateHud).toHaveBeenCalledWith(0, { elevation_chart: false });
  });

  it("offers the Chart size slider from 0.5 to 2 and updates the panel", () => {
    const spec = panelsAt("bottom");
    spec.statistics_panels[0]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    const slider = screen.getByRole("slider", { name: "Chart size" });
    expect(slider).toHaveAttribute("min", "0.5");
    expect(slider).toHaveAttribute("max", "2");
    expect(slider).toHaveAttribute("step", "0.1");
    expect(slider).toHaveValue("1");
    fireEvent.change(slider, { target: { value: "1.5" } });
    expect(onUpdateSpec.onUpdateHud).toHaveBeenCalledWith(0, { elevation_chart_scale: 1.5 });
  });

  it("offers the chart side with right as default", () => {
    const spec = panelsAt("bottom");
    spec.statistics_panels[0]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    const side = screen.getByRole("combobox", { name: "Chart side" });
    expect(side).toHaveValue("right");
    fireEvent.change(side, { target: { value: "left" } });
    expect(onUpdateSpec.onUpdateHud).toHaveBeenCalledWith(0, { elevation_chart_side: "left" });
  });

  it("clears the chart when its panel moves to a side", () => {
    const spec = panelsAt("top");
    spec.statistics_panels[0]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    fireEvent.change(within(panelGroup(0)).getByRole("combobox", { name: "Position" }), {
      target: { value: "left" },
    });
    const [{ statistics_panels }] = onUpdateSpec.mock.calls.at(-1)!;
    expect(statistics_panels[0]).toMatchObject({ position: "left", elevation_chart: false });
  });

  it("keeps the chart when its panel moves between top and bottom", () => {
    const spec = panelsAt("top");
    spec.statistics_panels[0]!.elevation_chart = true;
    const onUpdateSpec = renderInspector("hud", spec);
    fireEvent.change(within(panelGroup(0)).getByRole("combobox", { name: "Position" }), {
      target: { value: "bottom" },
    });
    expect(onUpdateSpec.onUpdateHud).toHaveBeenCalledWith(0, { position: "bottom" });
  });
});
