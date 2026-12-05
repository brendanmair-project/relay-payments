"use client";

// REL-78: the top of the replay page. A visitor sees the answer first (static routing approved X%, Relay approved Y%,
// the payments saved), can press Run for a new synthetic run from a seed they can see and change, and reads what
// happened in plain English. The model runs in this browser (app/lib/replay/sim): no network, no backend, and it is
// labelled simulated everywhere, never the recorded run (ADR-0018, ADR-0019 decision 7).
import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";

import { DataTable, RateChart, ShareChart } from "./SimCharts";
import {
  DEFAULT_PARAMS,
  RANGES,
  SLICE_SECONDS,
  paramsFromHash,
  paramsToHash,
  simulate,
  validateParams,
  type SimEvent,
  type SimParams,
  type SimResult,
} from "./lib/replay/sim";

type Form = Record<
  "seed" | "outageProcessor" | "outageStartS" | "outageLengthS" | "severityPct" | "volume" | "failureRatePct",
  string
>;

const toForm = (p: SimParams): Form => ({
  seed: String(p.seed),
  outageProcessor: p.outageProcessor,
  outageStartS: String(p.outageStartS),
  outageLengthS: String(p.outageLengthS),
  severityPct: String(p.severityPct),
  volume: String(p.volume),
  failureRatePct: String(p.failureRatePct),
});

const pct = (x: number) => `${Math.round(x * 100)}%`;
const dollars = (minor: number) => `$${(Math.round(minor / 10000) * 100).toLocaleString("en-US")}`;
const ICON: Record<SimEvent["kind"], string> = {
  "outage-start": "!",
  failover: "⇄",
  retest: "?",
  "outage-end": "✓",
  return: "↻",
  retries: "★",
  note: "i",
};

export default function SimulatedRun() {
  const [params, setParams] = useState<SimParams>(DEFAULT_PARAMS);
  const [result, setResult] = useState<SimResult>(() => simulate(DEFAULT_PARAMS));
  const [form, setForm] = useState<Form>(() => toForm(DEFAULT_PARAMS));
  const [errors, setErrors] = useState<string[]>([]);
  const [announce, setAnnounce] = useState("");

  // A shared link carries its parameters in the URL hash: apply them after the page has loaded and when the hash
  // changes (a pasted link in the same tab). Running here only replaces the hash, which does not fire this event.
  useEffect(() => {
    const apply = () => {
      if (!/[#&](seed|out|start|len|sev|vol|fail)=/.test(window.location.hash)) return;
      const shared = paramsFromHash(window.location.hash);
      setParams(shared);
      setForm(toForm(shared));
      setResult(simulate(shared));
    };
    apply();
    window.addEventListener("hashchange", apply);
    return () => window.removeEventListener("hashchange", apply);
  }, []);

  const run = (input: Record<string, unknown>) => {
    const checked = validateParams(input);
    setErrors(checked.errors);
    if (checked.errors.length > 0) return;
    const next = simulate(checked.params);
    setParams(checked.params);
    setForm(toForm(checked.params));
    setResult(next);
    window.history.replaceState(null, "", paramsToHash(checked.params));
    setAnnounce(
      `New run, seed ${checked.params.seed}: static routing approved ${pct(next.staticRate)}, Relay approved ${pct(next.relayRate)}.`,
    );
  };

  const set = (key: keyof Form) => (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value });
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    run(form);
  };

  const r = result;
  const slider = (
    key: "outageStartS" | "outageLengthS" | "severityPct" | "volume" | "failureRatePct",
    label: string,
    unit: string,
    hint: string,
  ) => (
    <div className="sim-field">
      <label htmlFor={`sim-${key}`}>
        {`${label} `}
        <span className="sim-val">{`${form[key]}${unit}`}</span>
      </label>
      <input
        id={`sim-${key}`}
        type="range"
        min={RANGES[key].min}
        max={RANGES[key].max}
        step={RANGES[key].step}
        value={form[key]}
        onChange={set(key)}
        aria-describedby={`sim-${key}-hint`}
      />
      <span className="sim-hint" id={`sim-${key}-hint`}>
        {hint}
      </span>
    </div>
  );

  return (
    <div className="sim-page">
      <a className="skip" href="#sim-run">
        Skip to the run controls
      </a>
      <header className="sim-top">
        <div className="sim-wrap sim-top-row">
          <span className="sim-logo">RELAY</span>
          <nav aria-label="Pages" className="sim-nav">
            <a href="#sim-chart">Success rate</a>
            <a href="#sim-timeline">What happened</a>
            <a href="#sim-recorded">Recorded story</a>
            <Link href="/incidents" prefetch={false}>
              Incidents
            </Link>
            <Link href="/analytics" prefetch={false}>
              Analytics
            </Link>
          </nav>
          <span className="sim-pill sim-pill-hero">Simulated in your browser: synthetic data</span>
        </div>
      </header>

      <div className="sim-hero">
        <div className="sim-wrap">
          <p className="sim-eyebrow">The problem · one outage, replayed</p>
          <h1>
            {`During a processor outage, static routing approved `}
            <mark>{pct(r.staticRate)}</mark>
            {` of payments. Relay approved `}
            <mark>{pct(r.relayRate)}</mark>.
          </h1>
          <p className="sim-lede">
            A merchant sends card payments through two processors. When one goes down, a fixed route keeps sending
            payments into it. Relay notices, routes around it, retries what failed, and explains every failure in plain
            language.
          </p>
        </div>
      </div>

      <div className="sim-wrap">
        <div className="sim-kpis" role="group" aria-label="Result of the run">
          <div className="sim-kpi sim-kpi-static">
            <h2>Without Relay (static routing)</h2>
            <div className="sim-num">{pct(r.staticRate)}</div>
            <span className="sim-tag">{"● every payment to Processor A, no retry"}</span>
            <div className="sim-meter" aria-hidden="true">
              <span style={{ width: pct(r.staticRate) }} />
            </div>
          </div>
          <div className="sim-kpi sim-kpi-relay">
            <h2>With Relay</h2>
            <div className="sim-num">{pct(r.relayRate)}</div>
            <span className="sim-tag">{"✓ failover and one retry"}</span>
            <div className="sim-meter" aria-hidden="true">
              <span style={{ width: pct(r.relayRate) }} />
            </div>
          </div>
          <div className="sim-kpi sim-kpi-saved">
            <h2>Payments saved</h2>
            <div className="sim-num">{`${r.saved >= 0 ? "+" : ""}${r.saved}`}</div>
            <p>{`of ${r.total} payments, worth about ${dollars(r.savedValueMinor)} (estimated order values, synthetic).`}</p>
          </div>
        </div>
        <p role="status" className="sim-sr">
          {announce}
        </p>

        <section className="sim-card" id="sim-run" aria-labelledby="sim-run-h">
          <div className="sim-row">
            <h2 id="sim-run-h">Generate a new run</h2>
            <span className="sim-pill">Simulated in your browser. Not the recorded run.</span>
          </div>
          <p className="sim-help">
            Change the story and press Run. The same seed always gives the same result, so you can share the link.
          </p>
          <form className="sim-form" onSubmit={onSubmit} noValidate>
            <div className="sim-field">
              <label htmlFor="sim-seed">Seed</label>
              <div className="sim-seed">
                <input
                  id="sim-seed"
                  className="mono"
                  inputMode="numeric"
                  autoComplete="off"
                  value={form.seed}
                  onChange={set("seed")}
                  aria-describedby="sim-seed-hint"
                />
                <button type="button" onClick={() => run({ ...form, seed: Math.floor(Math.random() * 1_000_000) })}>
                  Random
                </button>
              </div>
              <span className="sim-hint" id="sim-seed-hint">
                A whole number. Seed 7 is the committed outage demo.
              </span>
            </div>
            <div className="sim-field">
              <label htmlFor="sim-proc">Processor that goes down</label>
              <select
                id="sim-proc"
                value={form.outageProcessor}
                onChange={set("outageProcessor")}
                aria-describedby="sim-proc-hint"
              >
                <option value="A">Processor A (preferred, faster)</option>
                <option value="B">Processor B (backup)</option>
              </select>
              <span className="sim-hint" id="sim-proc-hint">
                Pick B to see Relay leave new payments on A.
              </span>
            </div>
            {slider("outageStartS", "Outage starts at", " s", "Seconds into a 300-second window.")}
            {slider("outageLengthS", "Outage lasts", " s", "10 to 200 seconds.")}
            {slider("severityPct", "Severity", "%", "Share of calls that fail. 100% is a full outage.")}
            {slider("volume", "Payment volume", "", "Payments in the 300-second window.")}
            {slider(
              "failureRatePct",
              "Everyday failure rate",
              "%",
              "Declines and time-outs outside the outage; Processor A's rate, B scales with it.",
            )}
            <div className="sim-actions">
              <button type="submit" className="primary">
                Run
              </button>
              <button type="button" onClick={() => run(toForm(DEFAULT_PARAMS))}>
                Reset to the committed demo
              </button>
            </div>
            {errors.length > 0 && (
              <div role="alert" className="sim-errors">
                <ul>
                  {errors.map((e) => (
                    <li key={e}>{e}</li>
                  ))}
                </ul>
              </div>
            )}
          </form>
        </section>

        <section className="sim-card" id="sim-chart" aria-labelledby="sim-chart-h">
          <h2 id="sim-chart-h">Success rate over time</h2>
          <p className="sim-help">{`Share of payments approved in each ${SLICE_SECONDS}-second slice. Hatched band: the outage. Simulated, seed ${params.seed}.`}</p>
          <div className="sim-two">
            <div>
              <RateChart result={r} />
              <ul className="sim-legend">
                <li>
                  <i className="sim-sw sim-sw-relay" aria-hidden="true" />
                  With Relay
                </li>
                <li>
                  <i className="sim-sw sim-sw-static" aria-hidden="true" />
                  Without Relay (static)
                </li>
                <li>
                  <i className="sim-sw sim-sw-band" aria-hidden="true" />
                  Outage window
                </li>
              </ul>
            </div>
            <div>
              <h3>Where Relay sent payments</h3>
              <p className="sim-help">Share of first-try traffic per processor, per slice.</p>
              <ShareChart result={r} />
              <ul className="sim-legend">
                <li>
                  <i className="sim-sw sim-sw-a" aria-hidden="true" />
                  Processor A
                </li>
                <li>
                  <i className="sim-sw sim-sw-b" aria-hidden="true" />
                  Processor B
                </li>
              </ul>
            </div>
          </div>
          <details className="sim-data">
            <summary>Show the numbers as a table</summary>
            <div className="sim-scroll" role="region" aria-label="Per-slice numbers" tabIndex={0}>
              <DataTable result={r} />
            </div>
          </details>
        </section>

        <section className="sim-card" id="sim-timeline" aria-labelledby="sim-timeline-h">
          <h2 id="sim-timeline-h">What happened</h2>
          <p className="sim-help">This simulated run, in plain English.</p>
          <ol className="sim-tl" aria-label="What happened">
            {r.events.map((e) => (
              <li key={`${e.kind}-${e.atS}`}>
                <span className={`sim-ic sim-ic-${e.kind}`} aria-hidden="true">
                  {ICON[e.kind]}
                </span>
                <span className="mono sim-time">{`${Math.round(e.atS)} s`}</span>
                <strong>{e.text}</strong>
              </li>
            ))}
          </ol>
        </section>

        <section className="sim-card" aria-labelledby="sim-rules-h">
          <h2 id="sim-rules-h">The three rules behind it</h2>
          <p className="sim-help">The same thresholds as Relay&apos;s router, reused in this simulation.</p>
          <div className="sim-rules">
            <div>
              <h3>1. Watch the last 60 seconds</h3>
              <p>If more than half of a processor&apos;s recent attempts (at least 5) fail, Relay marks it avoided.</p>
            </div>
            <div>
              <h3>2. Fail over</h3>
              <p>New payments go to the healthy processor until the avoided one looks healthy again.</p>
            </div>
            <div>
              <h3>3. Retry once elsewhere</h3>
              <p>
                A payment that timed out or hit the outage is retried once on the other processor. Declines and capture
                failures are final.
              </p>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
