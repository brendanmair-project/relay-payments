import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { RateChart, rateMarkers, troughGap } from "./SimCharts";
import { DEFAULT_PARAMS, simulate } from "./lib/replay/sim";

afterEach(cleanup);

describe("RateChart annotations", () => {
  const r = simulate(DEFAULT_PARAMS);

  it("marks outage start and recovery at times the simulation produced", () => {
    const markers = rateMarkers(r);
    expect(markers.map((m) => m.label)).toEqual(
      expect.arrayContaining([`Processor ${r.params.outageProcessor} down`, "Recovery"]),
    );
    const times = r.events.map((e) => e.atS);
    for (const m of markers) expect(times).toContain(m.atS);
  });

  it("labels the trough gap from plotted values and the line ends directly", () => {
    const gap = troughGap(r);
    expect(gap.pts).toBeGreaterThan(0);
    const { container } = render(<RateChart result={r} />);
    expect(screen.getByTestId("rate-gap")).toHaveTextContent(`+${gap.pts} pts`);
    expect(screen.getAllByTestId("rate-marker").length).toBe(rateMarkers(r).length);
    expect(container).toHaveTextContent(`Relay ${Math.round(r.relayRate * 100)}%`);
    expect(container).toHaveTextContent(`Static ${Math.round(r.staticRate * 100)}%`);
  });
});
