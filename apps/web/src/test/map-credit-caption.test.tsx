import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MapCreditCaption } from "../components/stage/MapCreditCaption";
import { creditStripRows } from "../lib/geo/layout";
import { TripStageCanvas } from "../components/stage/TripStageCanvas";
import { createDefaultRenderSpecV2, type ResolutionPreset } from "../lib/api/types";
import { buildMapAttributionCredits, formatMapAttributionCredits } from "../lib/geo/map-attribution";

const COPYRIGHT_URL = "https://www.openstreetmap.org/copyright";

function renderStage(mode: "interactive" | "deterministic", resolution: ResolutionPreset = "1920x1080") {
  const spec = { ...createDefaultRenderSpecV2(), resolution };
  const [width, height] = resolution.split("x").map(Number) as [number, number];
  return render(
    <TripStageCanvas
      stages={[]}
      spec={spec}
      progressRatio={0.5}
      durationS={20}
      travelDurationS={20}
      renderMode={mode}
      exactSize={mode === "deterministic" ? { width, height } : undefined}
    />,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("MapCreditCaption", () => {
  it("links OpenStreetMap to the copyright page in a new tab", () => {
    render(<MapCreditCaption credits={buildMapAttributionCredits("liberty")} />);
    const link = screen.getByRole("link", { name: "OpenStreetMap" });
    expect(link).toHaveAttribute("href", COPYRIGHT_URL);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it("shows the same text as the in-frame credit", () => {
    const credits = buildMapAttributionCredits("satellite-hybrid", "2026-11-30");
    render(<MapCreditCaption credits={credits} />);
    expect(screen.getByTestId("map-credit-caption")).toHaveTextContent(formatMapAttributionCredits(credits), {
      normalizeWhitespace: false,
    });
  });

  it("draws at 10 px", () => {
    render(<MapCreditCaption credits={buildMapAttributionCredits("liberty")} />);
    expect(screen.getByTestId("map-credit-caption").className).toMatch(/(^|\s)text-\[10px\](\s|$)/);
  });
});

describe("live map credit line", () => {
  it("renders outside the frame and outside every scaled layer", () => {
    renderStage("interactive");
    const frame = screen.getByTestId("editor-map-frame");
    const caption = screen.getByTestId("map-credit-caption");
    expect(frame.contains(caption)).toBe(false);
    for (let node: HTMLElement | null = caption; node; node = node.parentElement) {
      expect(node.style.transform).toBe("");
    }
  });

  it("repeats the in-frame credit text and keeps the in-frame credit", () => {
    renderStage("interactive");
    const frame = screen.getByTestId("editor-map-frame");
    const inFrame = within(frame).getByTestId("map-attribution");
    expect(screen.getByTestId("map-credit-caption").textContent).toBe(inFrame.textContent);
  });

  it("is absent from the export render, which keeps exactly one credit inside the frame", () => {
    renderStage("deterministic", "1080x1920");
    const frame = screen.getByTestId("deterministic-map-frame");
    expect(screen.queryByTestId("map-credit-caption")).toBeNull();
    expect(screen.getAllByTestId("map-attribution")).toHaveLength(1);
    expect(within(frame).getAllByTestId("map-attribution")).toHaveLength(1);
  });

  it("holds the resolution chip in the credit strip instead of over the frame", () => {
    renderStage("interactive");
    const frame = screen.getByTestId("editor-map-frame");
    const chip = screen.getByTestId("editor-resolution-chip");
    expect(frame.contains(chip)).toBe(false);
    expect(screen.getByTestId("map-credit-strip").contains(chip)).toBe(true);
    expect(screen.getByTestId("map-credit-strip").contains(screen.getByTestId("map-credit-caption"))).toBe(true);
  });

  it("reserves the credit strip when fitting the preview to the dock", () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private readonly callback: () => void) {}
        observe() {
          this.callback();
        }
        disconnect() {}
        unobserve() {}
      },
    );
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(900);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(616);
    renderStage("interactive", "1080x1920");
    const frame = screen.getByTestId("editor-map-frame");
    expect(frame.style.height).toBe("600px");
    expect(frame.style.width).toBe("337px");
  });

  it("reserves a second strip row when a narrow dock wraps the chip and the credit", () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private readonly callback: () => void) {}
        observe() {
          this.callback();
        }
        disconnect() {}
        unobserve() {}
      },
    );
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(360);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(616);
    renderStage("interactive", "1080x1920");
    expect(screen.getByTestId("map-credit-strip").style.height).toBe("32px");
    expect(screen.getByTestId("editor-map-frame").style.height).toBe("584px");
  });
});

describe("creditStripRows", () => {
  const credits = buildMapAttributionCredits("satellite-hybrid", "2026-11-30");

  it("fits the chip and the credit on one row in a wide dock", () => {
    expect(creditStripRows(credits, "1080x1920 • liberty", 1200)).toBe(1);
  });

  it("puts the chip on its own row and wraps the credit in a phone-wide dock", () => {
    const textW = formatMapAttributionCredits(credits).length * 5.8;
    expect(creditStripRows(credits, "1080x1920 • liberty", 360)).toBeGreaterThanOrEqual(1 + Math.ceil(textW / 360));
  });

  it("needs no chip row when there is no chip", () => {
    expect(creditStripRows(buildMapAttributionCredits("liberty"), null, 400)).toBe(1);
  });
});
