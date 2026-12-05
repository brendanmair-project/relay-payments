import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import SimulatedRun from "./SimulatedRun";
import { DEFAULT_PARAMS, simulate } from "./lib/replay/sim";

const pct = (x: number) => `${Math.round(x * 100)}%`;

beforeEach(() => {
  window.location.hash = "";
});
afterEach(cleanup);

describe("SimulatedRun", () => {
  it("leads with one sentence: static routing approved X%, Relay approved Y%, from the default seed", () => {
    const r = simulate(DEFAULT_PARAMS);
    render(<SimulatedRun />);
    const h1 = screen.getByRole("heading", { level: 1 });
    expect(h1).toHaveTextContent(`static routing approved ${pct(r.staticRate)} of payments`);
    expect(h1).toHaveTextContent(`Relay approved ${pct(r.relayRate)}`);
    const kpis = screen.getByRole("group", { name: "Result of the run" });
    expect(within(kpis).getByText(pct(r.staticRate))).toBeInTheDocument();
    expect(within(kpis).getByText(pct(r.relayRate))).toBeInTheDocument();
    expect(within(kpis).getByText(`+${r.saved}`)).toBeInTheDocument();
  });

  it("says in the header and beside the controls that the data is simulated in the browser and synthetic", () => {
    render(<SimulatedRun />);
    expect(screen.getAllByText(/simulated in your browser/i).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText(/synthetic/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/not the recorded run/i)).toBeInTheDocument();
  });

  it("has labelled controls for every parameter and a Run button", () => {
    render(<SimulatedRun />);
    const form = screen.getByRole("region", { name: "Generate a new run" });
    expect(within(form).getByRole("textbox", { name: "Seed" })).toHaveValue("7");
    for (const name of [
      /Processor that goes down/,
      /Outage starts at/,
      /Outage lasts/,
      /Severity/,
      /Payment volume/,
      /Everyday failure rate/,
    ])
      expect(within(form).getByLabelText(name)).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Run" })).toBeInTheDocument();
  });

  it("runs a new seed: the headline changes to that seed's result and the seed goes into the URL hash", () => {
    render(<SimulatedRun />);
    const expected = simulate({ ...DEFAULT_PARAMS, seed: 8 });
    fireEvent.change(screen.getByRole("textbox", { name: "Seed" }), { target: { value: "8" } });
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(`Relay approved ${pct(expected.relayRate)}`);
    expect(window.location.hash).toContain("seed=8");
  });

  it("shows an error for a bad seed and keeps the previous result", () => {
    render(<SimulatedRun />);
    const before = screen.getByRole("heading", { level: 1 }).textContent;
    fireEvent.change(screen.getByRole("textbox", { name: "Seed" }), { target: { value: "abc" } });
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/seed/i);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(before);
  });

  it("applies the parameters of a shared URL hash on load", () => {
    window.location.hash = "#seed=9&vol=500";
    render(<SimulatedRun />);
    const expected = simulate({ ...DEFAULT_PARAMS, seed: 9, volume: 500 });
    expect(screen.getByRole("textbox", { name: "Seed" })).toHaveValue("9");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(`Relay approved ${pct(expected.relayRate)}`);
  });

  it("shows the success-rate chart, the traffic share chart, a data table and the plain-English timeline", () => {
    render(<SimulatedRun />);
    expect(screen.getByRole("img", { name: /success rate over time/i })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /traffic share/i })).toBeInTheDocument();
    expect(screen.getByText(/show the numbers as a table/i)).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "What happened" });
    expect(within(list).getAllByRole("listitem").length).toBeGreaterThanOrEqual(3);
    expect(within(list).getByText(/Processor A went down/)).toBeInTheDocument();
  });
});
