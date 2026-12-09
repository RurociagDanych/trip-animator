import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const uplotMock = vi.hoisted(() => ({
  created: vi.fn(),
  destroyed: vi.fn(),
}));

vi.mock("uplot", () => ({
  default: class {
    constructor() {
      uplotMock.created();
    }
    destroy() {
      uplotMock.destroyed();
    }
  },
}));

import { TelemetryChart } from "../components/charts/TelemetryChart";

const POINTS = [
  { cum_dist_m: 0, elev_m: 100, speed_mps: 6, grade_pct: 2, hr_bpm: null, watts: null },
  { cum_dist_m: 5000, elev_m: 250, speed_mps: 5, grade_pct: 3, hr_bpm: null, watts: null },
  { cum_dist_m: 10_000, elev_m: 400, speed_mps: 5, grade_pct: 4, hr_bpm: null, watts: null },
];

describe("TelemetryChart uPlot lifecycle", () => {
  beforeEach(() => {
    uplotMock.created.mockClear();
    uplotMock.destroyed.mockClear();
    vi.spyOn(window.navigator, "userAgent", "get").mockReturnValue("test-browser");
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as unknown as RenderingContext,
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("creates uPlot once across parent re-renders with new inline callbacks", () => {
    const props = { points: POINTS, totalDistanceM: 10_000, units: "metric" as const };
    const { rerender } = render(
      <TelemetryChart
        {...props}
        progressRatio={0}
        onSeek={() => undefined}
        onTrimBrush={() => undefined}
      />,
    );
    for (const ratio of [0.1, 0.2, 0.3]) {
      rerender(
        <TelemetryChart
          {...props}
          progressRatio={ratio}
          onSeek={() => undefined}
          onTrimBrush={() => undefined}
        />,
      );
    }
    expect(uplotMock.created).toHaveBeenCalledTimes(1);
    expect(uplotMock.destroyed).not.toHaveBeenCalled();
  });

  it("recreates uPlot when the data changes", () => {
    const props = { totalDistanceM: 10_000, units: "metric" as const, progressRatio: 0 };
    const { rerender } = render(
      <TelemetryChart {...props} points={POINTS} onSeek={() => undefined} />,
    );
    rerender(<TelemetryChart {...props} points={POINTS.slice(0, 2)} onSeek={() => undefined} />);
    expect(uplotMock.created).toHaveBeenCalledTimes(2);
    expect(uplotMock.destroyed).toHaveBeenCalledTimes(1);
  });
});
