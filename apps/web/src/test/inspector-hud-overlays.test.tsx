import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { InspectorPanel } from "../components/editor/InspectorPanel";
import { createDefaultRenderSpecV2, type RenderSpecV2 } from "../lib/api/types";

const OVERLAY_TOGGLES = [/Elevation Chart$/, /Stage Chapter Card$/, /Trip finale poster/];

function renderInspector(section: "route" | "hud", spec: RenderSpecV2) {
  const onUpdateSpec = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <InspectorPanel
        projectId="proj-1"
        section={section}
        spec={spec}
        stageCount={2}
        onSelectSection={vi.fn()}
        onUpdateSpec={onUpdateSpec}
        onUpdateHud={vi.fn()}
        onFlushSave={async () => true}
      />
    </QueryClientProvider>,
  );
  return onUpdateSpec;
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

  it("lists the three overlay toggles in an Overlays group of the HUD tab", () => {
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

  it("orders the overlays Elevation Chart, Stage Chapter Card, Trip finale poster", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    const group = screen.getByRole("group", { name: "Overlays" });
    const labels = within(group)
      .getAllByRole("checkbox")
      .map((box) => box.closest("label")?.textContent ?? "");
    expect(labels).toEqual(["Elevation Chart", "Stage Chapter Card", "Trip finale poster"]);
  });

  it("updates the spec from each overlay toggle", () => {
    const onUpdateSpec = renderInspector("hud", createDefaultRenderSpecV2());
    fireEvent.click(screen.getByRole("checkbox", { name: /Elevation Chart$/ }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ elevation_chart_overlay: true });
    fireEvent.click(screen.getByRole("checkbox", { name: /Stage Chapter Card$/ }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ show_chapter_cards: true });
    fireEvent.click(screen.getByRole("checkbox", { name: /Trip finale poster/ }));
    expect(onUpdateSpec).toHaveBeenCalledWith({ show_finale_poster: true });
  });

  it("shows no scale slider while the overlay toggles are off", () => {
    renderInspector("hud", createDefaultRenderSpecV2());
    expect(screen.queryByRole("slider", { name: "Elevation Chart scale" })).not.toBeInTheDocument();
    expect(screen.queryByRole("slider", { name: "Stage Chapter Card scale" })).not.toBeInTheDocument();
  });

  it("shows the Elevation Chart slider only when its toggle is on", () => {
    const spec = { ...createDefaultRenderSpecV2(), elevation_chart_overlay: true };
    const onUpdateSpec = renderInspector("hud", spec);
    const slider = screen.getByRole("slider", { name: "Elevation Chart scale" });
    expect(slider).toHaveAttribute("min", "0.5");
    expect(slider).toHaveAttribute("max", "2");
    expect(slider).toHaveAttribute("step", "0.1");
    expect(slider).toHaveValue("1");
    expect(within(screen.getByRole("group", { name: "Overlays" })).getByText("1.0×")).toBeInTheDocument();
    expect(screen.queryByRole("slider", { name: "Stage Chapter Card scale" })).not.toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "1.5" } });
    expect(onUpdateSpec).toHaveBeenCalledWith({ elevation_chart_scale: 1.5 });
  });

  it("shows the Stage Chapter Card slider only when its toggle is on", () => {
    const spec = { ...createDefaultRenderSpecV2(), show_chapter_cards: true, chapter_card_scale: 1.3 };
    const onUpdateSpec = renderInspector("hud", spec);
    const slider = screen.getByRole("slider", { name: "Stage Chapter Card scale" });
    expect(slider).toHaveValue("1.3");
    expect(within(screen.getByRole("group", { name: "Overlays" })).getByText("1.3×")).toBeInTheDocument();
    expect(screen.queryByRole("slider", { name: "Elevation Chart scale" })).not.toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "0.7" } });
    expect(onUpdateSpec).toHaveBeenCalledWith({ chapter_card_scale: 0.7 });
  });

  it("gives the finale poster no slider", () => {
    renderInspector("hud", { ...createDefaultRenderSpecV2(), show_finale_poster: true });
    const group = screen.getByRole("group", { name: "Overlays" });
    expect(within(group).queryAllByRole("slider")).toHaveLength(0);
  });
});
