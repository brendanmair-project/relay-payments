// REL-78: the in-browser model. Deterministic for a seed, its parameters validated, its rules the router's rules, and
// its rates within a stated tolerance of the recorded outage demo (replay/story.json, /api/analytics/baseline).
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { DEFAULT_PARAMS, mulberry32, paramsFromHash, paramsToHash, simulate, validateParams, type SimParams } from ".";

const run = (over: Partial<SimParams> = {}) => simulate({ ...DEFAULT_PARAMS, ...over });

describe("mulberry32", () => {
  it("repeats for a seed and gives the documented first numbers for seed 1", () => {
    const a = mulberry32(1);
    expect([a(), a(), a()]).toEqual([0.6270739405881613, 0.002735721180215478, 0.5274470399599522]);
    const b = mulberry32(1);
    expect(b()).toBe(0.6270739405881613);
  });
  it("differs between seeds and stays in [0, 1)", () => {
    const a = mulberry32(1);
    const b = mulberry32(2);
    expect(a()).not.toBe(b());
    const c = mulberry32(99);
    for (let i = 0; i < 1000; i++) {
      const v = c();
      expect(v).toBeGreaterThanOrEqual(0);
      expect(v).toBeLessThan(1);
    }
  });
});

describe("simulate", () => {
  it("gives identical results for the same seed and parameters (deterministic)", () => {
    const first = run();
    const second = run();
    expect(first.total).toBe(300);
    expect(JSON.stringify(second)).toBe(JSON.stringify(first));
  });

  it("gives a different run for a different seed", () => {
    expect(JSON.stringify(run({ seed: 8 }))).not.toBe(JSON.stringify(run({ seed: 7 })));
  });

  it("counts every payment once in the time slices, and routes each Relay payment to A or B", () => {
    const r = run({ volume: 500 });
    expect(r.total).toBe(500);
    expect(r.buckets.reduce((n, b) => n + b.payments, 0)).toBe(500);
    expect(r.buckets.reduce((n, b) => n + b.relayToA + b.relayToB, 0)).toBe(500);
    expect(r.buckets.reduce((n, b) => n + b.staticApproved, 0)).toBe(r.staticApproved);
    expect(r.buckets.reduce((n, b) => n + b.relayApproved, 0)).toBe(r.relayApproved);
    expect(r.saved).toBe(r.relayApproved - r.staticApproved);
  });

  it("static routing sends every payment to Processor A and never retries: no approvals inside a full outage of A", () => {
    const r = run({ outageProcessor: "A", outageStartS: 100, outageLengthS: 200, severityPct: 100 });
    const inside = r.buckets.filter((b) => b.startS >= 100 && b.startS < 300);
    expect(inside.length).toBeGreaterThan(0);
    expect(inside.every((b) => b.staticApproved === 0)).toBe(true);
  });

  it("Relay fails over to Processor B during an outage of A, and records the failover in the events", () => {
    const r = run();
    expect(r.failoverRouted).toBeGreaterThan(20);
    expect(r.events.some((e) => e.kind === "failover")).toBe(true);
    expect(r.events.map((e) => e.kind)).toContain("outage-start");
    expect(r.events.map((e) => e.kind)).toContain("outage-end");
    const times = r.events.map((e) => e.atS);
    expect(times).toEqual([...times].sort((a, b) => a - b));
  });

  it("retries a failed authorization once on the other processor", () => {
    const r = run();
    expect(r.retried).toBeGreaterThan(0);
    expect(r.retriedApproved).toBeGreaterThan(0);
    expect(r.retriedApproved).toBeLessThanOrEqual(r.retried);
  });

  it("makes no difference to routing when the outage is on the backup processor B", () => {
    const r = run({ outageProcessor: "B" });
    expect(r.total).toBe(300);
    expect(r.failoverRouted).toBe(0);
    expect(Math.abs(r.relayRate - r.staticRate)).toBeLessThan(0.1);
  });

  it("keeps rates between 0 and 1", () => {
    for (const seed of [1, 2, 3, 4, 5]) {
      const r = run({ seed });
      expect(r.staticRate).toBeGreaterThan(0);
      expect(r.relayRate).toBeLessThanOrEqual(1);
      expect(r.staticRate).toBeLessThanOrEqual(1);
    }
  });
});

describe("agreement with the recorded outage demo", () => {
  // /api/analytics/baseline at the end of the recording: the committed seed-7 run of 300 payments with Processor A
  // down for payments 100 to 199. Tolerance (owner decision 2026-12-01): 3 points static, 4 points Relay.
  const doc = JSON.parse(readFileSync(join(__dirname, "..", "..", "..", "..", "replay", "story.json"), "utf8")) as {
    series: Record<string, { body: { success_rate_static_pct: number; success_rate_relay_pct: number } }[]>;
  };
  const recorded = doc.series["/api/analytics/baseline"].at(-1)!.body;
  const STATIC_TOL = 3;
  const RELAY_TOL = 4;

  it("reads the recorded baseline (58% static, 89% with Relay)", () => {
    expect(recorded.success_rate_static_pct).toBe(58);
    expect(recorded.success_rate_relay_pct).toBe(89);
  });

  it("with the default parameters, seed 7 is within the tolerance of the recorded rates", () => {
    const r = run();
    expect(Math.abs(r.staticRate * 100 - recorded.success_rate_static_pct)).toBeLessThanOrEqual(STATIC_TOL);
    expect(Math.abs(r.relayRate * 100 - recorded.success_rate_relay_pct)).toBeLessThanOrEqual(RELAY_TOL);
  });

  it("the mean over seeds 1 to 50 is within the same tolerance", () => {
    let s = 0;
    let q = 0;
    for (let seed = 1; seed <= 50; seed++) {
      const r = run({ seed });
      s += r.staticRate;
      q += r.relayRate;
    }
    expect(Math.abs((s / 50) * 100 - recorded.success_rate_static_pct)).toBeLessThanOrEqual(STATIC_TOL);
    expect(Math.abs((q / 50) * 100 - recorded.success_rate_relay_pct)).toBeLessThanOrEqual(RELAY_TOL);
  });
});

describe("validateParams", () => {
  it("accepts the defaults", () => {
    expect(validateParams({ ...DEFAULT_PARAMS })).toEqual({ params: DEFAULT_PARAMS, errors: [] });
  });
  it("rejects a seed that is not a whole number from 0 to 4294967295 and keeps the default for it", () => {
    for (const bad of ["abc", -1, 1.5, 4294967296, ""]) {
      const { params, errors } = validateParams({ ...DEFAULT_PARAMS, seed: bad });
      expect(errors.join(" ")).toMatch(/seed/i);
      expect(params.seed).toBe(DEFAULT_PARAMS.seed);
    }
  });
  it("accepts a numeric string for every number and rejects values outside the documented ranges", () => {
    const ok = validateParams({ ...DEFAULT_PARAMS, seed: "42", volume: "500", severityPct: "60" });
    expect(ok.errors).toEqual([]);
    expect(ok.params).toMatchObject({ seed: 42, volume: 500, severityPct: 60 });
    const bad = validateParams({
      ...DEFAULT_PARAMS,
      volume: 99,
      outageLengthS: 5,
      severityPct: 101,
      failureRatePct: 31,
      outageStartS: 295,
      outageProcessor: "C",
    });
    expect(bad.errors).toHaveLength(6);
    expect(bad.params).toEqual(DEFAULT_PARAMS);
  });
});

describe("the share hash", () => {
  it("round-trips parameters through the URL hash", () => {
    const p: SimParams = {
      seed: 12345,
      outageProcessor: "B",
      outageStartS: 30,
      outageLengthS: 60,
      severityPct: 70,
      volume: 800,
      failureRatePct: 9,
    };
    const hash = paramsToHash(p);
    expect(hash).toMatch(/^#/);
    expect(paramsFromHash(hash)).toEqual(p);
  });
  it("falls back to the defaults for an empty, unknown or hostile hash", () => {
    expect(paramsFromHash("")).toEqual(DEFAULT_PARAMS);
    expect(paramsFromHash("#story")).toEqual(DEFAULT_PARAMS);
    expect(paramsFromHash("#seed=<script>&vol=9999999")).toEqual(DEFAULT_PARAMS);
  });
  it("keeps the valid fields of a partly valid hash", () => {
    expect(paramsFromHash("#seed=99&vol=1")).toEqual({ ...DEFAULT_PARAMS, seed: 99 });
  });
});
