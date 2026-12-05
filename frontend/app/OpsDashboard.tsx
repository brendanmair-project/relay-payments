"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { runStateFromCount, type AgentRunListItem, type Hold } from "./lib/agent";
import { formatTime } from "./lib/format";
import type { Incident } from "./lib/types";
import { REPLAY } from "./lib/replay/enabled";

const REFRESH_MS = 3000;

type Data = { incidents: Incident[]; runs: AgentRunListItem[]; holds: Hold[] };

// The operations dashboard (REL-72): open incidents with the severity the agent found, the agent's status for each,
// the actions waiting for approval and the active processor hold. Everything is read through the console's server
// routes; lifting a hold is a same-origin POST.
export default function OpsDashboard({ intervalMs = REFRESH_MS }: { intervalMs?: number }) {
  const [data, setData] = useState<Data | null>(null);
  const [failed, setFailed] = useState(false);
  const [lifting, setLifting] = useState(false);
  const [answer, setAnswer] = useState<{ ok: boolean; text: string } | null>(null);
  const active = useRef(true);

  const load = useCallback(async () => {
    try {
      const [incidents, runs, holds] = await Promise.all([
        fetch("/api/incidents?limit=20", { cache: "no-store" }),
        fetch("/api/agent/runs", { cache: "no-store" }),
        fetch("/api/routing/holds", { cache: "no-store" }),
      ]);
      if (!incidents.ok || !runs.ok || !holds.ok) throw new Error("status");
      const next: Data = {
        incidents: ((await incidents.json()) as { items: Incident[] }).items,
        runs: ((await runs.json()) as { items: AgentRunListItem[] }).items,
        holds: ((await holds.json()) as { active: Hold[] }).active,
      };
      if (!active.current) return;
      setData(next);
      setFailed(false);
    } catch {
      if (active.current) setFailed(true);
    }
  }, []);

  useEffect(() => {
    active.current = true;
    // Deferred a tick so the effect itself sets no state synchronously.
    const first = setTimeout(() => void load(), 0);
    const timer = setInterval(() => void load(), intervalMs);
    return () => {
      active.current = false;
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [load, intervalMs]);

  async function lift(hold: Hold) {
    setLifting(true);
    setAnswer(null);
    try {
      const res = await fetch(`/api/routing/holds/${encodeURIComponent(hold.id)}/lift`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: "{}",
      });
      if (!active.current) return;
      setAnswer(
        res.ok
          ? { ok: true, text: `Hold lifted: Processor ${hold.processor} takes new payments again.` }
          : res.status === 409
            ? { ok: false, text: "Could not lift the hold: it had already ended or been lifted." }
            : { ok: false, text: "Could not lift the hold. Try again." },
      );
      void load();
    } catch {
      if (active.current) setAnswer({ ok: false, text: "Could not reach the server. Try again." });
    } finally {
      if (active.current) setLifting(false);
    }
  }

  const open = data?.incidents.filter((i) => i.status !== "resolved") ?? [];
  const runOf = (incidentId: string) => data?.runs.find((r) => r.incident_id === incidentId);
  const waiting = open.reduce((n, i) => n + (runOf(i.id)?.pending_action_count ?? 0), 0);
  const hold = data?.holds[0];

  return (
    <section aria-labelledby="ops-heading" className="card">
      <div className="bar">
        <h2 id="ops-heading">Operations</h2>
      </div>
      {data === null ? (
        <p className="note">{failed ? "Could not load the operations data. Retrying." : "Loading operations..."}</p>
      ) : (
        <>
          {failed && <p className="banner">Could not load the operations data. Showing the last data. Retrying.</p>}
          <div className="ops-figures">
            <div role="group" aria-label="Open incidents" className="ops-figure">
              <p className="ops-label">Open incidents</p>
              <p className="ops-number">{open.length}</p>
            </div>
            <div role="group" aria-label="Actions waiting for approval" className="ops-figure">
              <p className="ops-label">Actions waiting for approval</p>
              <p className="ops-number">{waiting}</p>
            </div>
            <div role="group" aria-label="Processor hold" className="ops-figure">
              <p className="ops-label">Processor hold</p>
              {hold ? (
                <>
                  <p>{`Processor ${hold.processor} held until ${formatTime(hold.ends_at)}`}</p>
                  <p>
                    <button type="button" onClick={() => void lift(hold)} disabled={lifting || REPLAY}>
                      Lift hold
                    </button>
                  </p>
                </>
              ) : (
                <p>No processor hold</p>
              )}
            </div>
          </div>
          {answer && (
            <p role={answer.ok ? "status" : "alert"} className="banner">
              {answer.text}
            </p>
          )}
          {open.length === 0 ? (
            <p className="note">No open incidents: the agent is idle.</p>
          ) : (
            <ul className="ops-list">
              {open.map((incident) => {
                const run = runOf(incident.id);
                const pending = run?.pending_action_count ?? 0;
                return (
                  <li key={incident.id} aria-label={incident.title} className="ops-incident">
                    <p>
                      <Link href={`/incidents/${incident.id}`}>{incident.title}</Link>
                    </p>
                    <p className="mono">
                      {`Severity: ${run?.severity ?? "not classified yet"} | Agent: ${run ? runStateFromCount(run, pending).text : "not started yet"}`}
                    </p>
                    {pending > 0 && (
                      <p className="mono">
                        {`${pending} ${pending === 1 ? "action" : "actions"} waiting for approval `}
                        <Link href={`/incidents/${incident.id}`}>Review the action</Link>
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
