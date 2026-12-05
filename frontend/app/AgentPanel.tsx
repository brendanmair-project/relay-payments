"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  actionResultWords,
  actionStatusWords,
  actionTitle,
  confidenceWords,
  durationWords,
  fallbackWords,
  modelFallbackWords,
  runState,
  sourceWords,
  stepKindWords,
  type AgentAction,
  type AgentRunDetail,
  type AgentRunListItem,
  type AgentStep,
} from "./lib/agent";
import { formatTime } from "./lib/format";
import { REPLAY } from "./lib/replay/enabled";

const POLL_MS = 1000;
const FRESH_MS = 1500;
const HOME_STEPS = 3;

type Phase = "loading" | "none" | "error" | "ready";
type Answer = { ok: boolean; text: string };

// Motion only for a step that arrives after the first load, and never when the visitor asks for reduced motion.
function motionAllowed(): boolean {
  return typeof window.matchMedia !== "function" || !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function refusal(status: number, body: unknown): string {
  const error = (body as { error?: { code?: unknown; message?: unknown } } | null)?.error;
  switch (error?.code) {
    case "action_not_pending":
      return "Refused: this action was no longer pending, so nothing ran.";
    case "action_expired":
      return "Refused: this action expired or is no longer allowed, so nothing ran.";
    case "action_not_allowed":
      return "Refused: this action is not on the allowed list, so nothing ran.";
    default:
      return `Failed: ${typeof error?.message === "string" && error.message ? error.message : `the server answered ${status}`}`;
  }
}

// What the console home follows: a run waiting for approval (the oldest first), else a running run, else the most
// recent run that is not final; none means the agent is idle.
export function pickHomeRun(items: AgentRunListItem[]): AgentRunListItem | undefined {
  const open = items.filter((i) => !i.is_final);
  const newestFirst = [...open].sort((a, b) => b.started_at.localeCompare(a.started_at));
  const waiting = open
    .filter((i) => i.pending_action_count > 0)
    .sort((a, b) => a.started_at.localeCompare(b.started_at));
  return waiting[0] ?? newestFirst.find((i) => i.status === "running") ?? newestFirst[0];
}

// The live view of one agent run (REL-72): its steps as they are written, its actions and the approve and reject
// buttons. Polls the console's server route about once a second while the run is not final (`after_seq` so each poll
// returns only new steps); the API key stays on the server (ADR-0009, ADR-0012).
export default function AgentPanel({
  incidentId,
  intervalMs = POLL_MS,
  onDecision,
}: {
  incidentId?: string;
  intervalMs?: number;
  /** Called after the server accepted an approval or rejection, so the page can reload what the action changed. */
  onDecision?: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [run, setRun] = useState<AgentRunDetail | null>(null);
  const [fresh, setFresh] = useState<ReadonlySet<number>>(new Set());
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [expanded, setExpanded] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const runId = useRef<string | null>(null);
  const stepsRef = useRef<AgentStep[]>([]);
  const isFinal = useRef(false);
  const active = useRef(true);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);

  const tick = useCallback(async () => {
    try {
      // The incident page follows its one run. The console home looks at the run list on every poll, so it can move
      // to a run that starts waiting for a person.
      if (runId.current === null || !incidentId) {
        const query = incidentId ? `?incident_id=${encodeURIComponent(incidentId)}` : "";
        const res = await fetch(`/api/agent/runs${query}`, { cache: "no-store" });
        if (!res.ok) throw new Error(String(res.status));
        const { items } = (await res.json()) as { items: AgentRunListItem[] };
        const pick = incidentId ? items[0] : pickHomeRun(items);
        if (!active.current) return;
        if (!pick) {
          runId.current = null;
          stepsRef.current = [];
          setRun(null);
          return setPhase("none");
        }
        if (runId.current !== pick.id) {
          runId.current = pick.id;
          stepsRef.current = [];
          setFresh(new Set());
          setExpanded(false);
        }
      }
      const id = runId.current;
      const after = stepsRef.current.reduce((m, s) => Math.max(m, s.seq), 0);
      const res = await fetch(`/api/agent/runs/${id}${after > 0 ? `?after_seq=${after}` : ""}`, { cache: "no-store" });
      if (!active.current) return;
      if (res.status === 404) {
        // The run is gone (a demo reset): start looking again.
        runId.current = null;
        stepsRef.current = [];
        setRun(null);
        return setPhase("none");
      }
      if (!res.ok) throw new Error(String(res.status));
      const body = (await res.json()) as AgentRunDetail;
      if (!active.current) return;
      if (!incidentId && body.is_final) {
        // The console home follows the open incident only: when its run ends, the agent is idle again.
        runId.current = null;
        stepsRef.current = [];
        setRun(null);
        return setPhase("none");
      }
      const known = new Set(stepsRef.current.map((s) => s.seq));
      const added = body.steps.filter((s) => !known.has(s.seq));
      const first = stepsRef.current.length === 0;
      stepsRef.current = [...stepsRef.current, ...added];
      isFinal.current = body.is_final;
      setRun({ ...body, steps: stepsRef.current });
      setPhase("ready");
      if (!first && added.length > 0 && motionAllowed()) {
        const seqs = added.map((s) => s.seq);
        setFresh((prev) => new Set([...prev, ...seqs]));
        timers.current.push(
          setTimeout(() => {
            if (active.current) setFresh((prev) => new Set([...prev].filter((s) => !seqs.includes(s))));
          }, FRESH_MS),
        );
      }
    } catch {
      if (active.current) setPhase((p) => (p === "ready" ? p : "error"));
    }
  }, [incidentId]);

  useEffect(() => {
    active.current = true;
    runId.current = null;
    stepsRef.current = [];
    isFinal.current = false;
    let next: ReturnType<typeof setTimeout>;
    const loop = async () => {
      await tick();
      if (!active.current || isFinal.current) return;
      next = setTimeout(() => void loop(), runId.current ? intervalMs : intervalMs * 3);
    };
    next = setTimeout(() => void loop(), 0);
    const pending = timers.current;
    return () => {
      active.current = false;
      clearTimeout(next);
      pending.forEach(clearTimeout);
    };
  }, [tick, intervalMs]);

  async function decide(action: AgentAction, kind: "approve" | "reject", body: unknown = {}) {
    if (!run) return;
    setBusy(action.id);
    let answer: Answer;
    try {
      const res = await fetch(`/api/agent/runs/${run.id}/actions/${action.id}/${kind}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      const parsed: unknown = await res.json().catch(() => null);
      if (res.ok)
        answer = {
          ok: true,
          text:
            kind === "approve"
              ? `Done: ${actionResultWords(parsed as AgentAction)}`.trim()
              : "Rejected: the agent will not recommend this again for 30 minutes.",
        };
      else answer = { ok: false, text: refusal(res.status, parsed) };
    } catch {
      answer = { ok: false, text: "Failed: could not reach the server. Try again." };
    }
    if (!active.current) return;
    if (answer.ok) onDecision?.();
    setAnswers((prev) => ({ ...prev, [action.id]: answer }));
    setBusy(null);
    setRejecting(null);
    setReason("");
    void tick();
  }

  const compact = !incidentId;
  const state = runState(run, run?.actions ?? []);
  const model = run ? modelFallbackWords(run.steps) : null;
  const pending = run?.actions.filter((a) => a.status === "pending") ?? [];
  const decided = (run?.actions ?? []).filter((a) => a.status !== "pending").reverse();

  return (
    <section aria-labelledby="agent-heading" className="card agent">
      <div className="bar">
        <h2 id="agent-heading">AI operations agent</h2>
      </div>
      {phase === "loading" && <p className="note">Loading the agent&apos;s run...</p>}
      {phase === "error" && <p className="note">Could not load the agent&apos;s run. Retrying.</p>}
      {phase === "none" && (
        <p role="status" aria-label="Agent status" className="agent-state agent-state-idle">
          {incidentId ? "No agent run yet for this incident: the agent starts one shortly." : state.text}
        </p>
      )}
      {phase === "ready" && run && (
        <>
          <p role="status" aria-label="Agent status" className={`agent-state agent-state-${state.key}`}>
            {state.text}
          </p>
          <p className="mono fine-dark">
            {`Severity: ${run.severity ?? "not classified yet"} | Cause: ${run.cause ?? "not known yet"} | ${confidenceWords(run.confidence)} | Started ${formatTime(run.started_at)}`}
          </p>
          {model && <p className="banner">{model}</p>}

          {(pending.length > 0 || decided.length > 0) && (
            <div className="actions" role="group" aria-label="Agent actions">
              {[...pending, ...decided].map((action) => (
                <ActionCard
                  key={action.id}
                  action={action}
                  answer={answers[action.id]}
                  busy={busy === action.id}
                  anyBusy={busy !== null}
                  rejecting={rejecting === action.id}
                  reason={reason}
                  onReason={setReason}
                  onApprove={() => void decide(action, "approve")}
                  onStartReject={() => {
                    setRejecting(action.id);
                    setReason("");
                  }}
                  onCancel={() => setRejecting(null)}
                  onReject={() => void decide(action, "reject", { reason: reason.trim() })}
                />
              ))}
            </div>
          )}

          <h3>Steps</h3>
          <ol aria-label="Agent steps" aria-live="polite" aria-relevant="additions" className="steps-list">
            {run.steps.map((step, i) =>
              compact && !expanded && i < run.steps.length - HOME_STEPS ? null : (
                <StepItem key={step.seq} step={step} n={i + 1} isNew={fresh.has(step.seq)} />
              ),
            )}
          </ol>
          {compact && run.steps.length > HOME_STEPS && (
            <p>
              <button type="button" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
                {expanded ? `Show only the latest ${HOME_STEPS} steps` : `Show all ${run.steps.length} steps`}
              </button>
            </p>
          )}
        </>
      )}
    </section>
  );
}

function ConfidenceChip({ confidence }: { confidence: string | null }) {
  const level = confidence === "high" || confidence === "medium" || confidence === "low" ? confidence : "none";
  return <span className={`chip chip-conf chip-conf-${level}`}>{confidenceWords(confidence)}</span>;
}

function StepItem({ step, n, isNew }: { step: AgentStep; n: number; isNew: boolean }) {
  const why = fallbackWords(step.fallback_reason, step.output.contradicted);
  return (
    <li className={`step step-${step.kind}${isNew ? " step-new" : ""}`}>
      <p className="step-head">
        <strong>{`${n}. ${stepKindWords(step.kind)}`}</strong>
      </p>
      <p>{step.rationale}</p>
      {why && <p className="step-why">{`Why the rules answered: ${why}.`}</p>}
      <p className="step-meta mono">
        {formatTime(step.created_at)} <span className="chip chip-source">{sourceWords(step)}</span>
        {step.confidence && (
          <>
            {" "}
            <ConfidenceChip confidence={step.confidence} />
          </>
        )}
        {` Took ${durationWords(step.duration_ms)}`}
      </p>
    </li>
  );
}

function ActionCard(props: {
  action: AgentAction;
  answer: Answer | undefined;
  busy: boolean;
  anyBusy: boolean;
  rejecting: boolean;
  reason: string;
  onReason: (value: string) => void;
  onApprove: () => void;
  onStartReject: () => void;
  onCancel: () => void;
  onReject: () => void;
}) {
  const { action, answer } = props;
  const title = actionTitle(action);
  const result = actionResultWords(action);
  const fieldId = `reject-reason-${action.id}`;
  const pending = action.status === "pending";
  const wording = action.model_wording && (
    <>
      <p className="quote-label">The model&apos;s wording</p>
      <p className="quote">{action.model_wording}</p>
    </>
  );
  return (
    <div
      role="group"
      aria-label={`Action: ${title}`}
      className={`action ${pending ? "action-pending" : `action-decided action-${action.status}`}`}
    >
      {pending ? (
        <>
          <div className="bar">
            <h3>{`Recommended next step: ${title}`}</h3>
            <span className="status action-pending">{actionStatusWords(action.status)}</span>
          </div>
          <p>{action.rationale}</p>
          {wording}
          <p className="mono fine-dark">
            <ConfidenceChip confidence={action.confidence} /> {`Expires ${formatTime(action.expires_at)}`}
          </p>
        </>
      ) : (
        <>
          <p className="decided-line">
            <span className={`status action-${action.status}`}>{actionStatusWords(action.status)}</span>{" "}
            <strong>{title}</strong> <span className="mono fine-dark">{formatTime(action.decided_at)}</span>{" "}
            <span>{result}</span>
          </p>
          <details>
            <summary>Why it was recommended</summary>
            <p>{action.rationale}</p>
            {wording}
            <p className="mono fine-dark">
              <ConfidenceChip confidence={action.confidence} />
            </p>
          </details>
        </>
      )}
      {action.status === "pending" && (
        <>
          {!props.rejecting && (
            <p className="buttons">
              <button type="button" className="primary" onClick={props.onApprove} disabled={props.anyBusy || REPLAY}>
                Approve
              </button>{" "}
              <button type="button" onClick={props.onStartReject} disabled={props.anyBusy || REPLAY}>
                Reject
              </button>
            </p>
          )}
          {REPLAY && <p className="fine-dark">Recorded run: approvals were made by a script.</p>}
          {props.rejecting && (
            <div className="reject-form">
              <label htmlFor={fieldId}>Reason for rejecting (1 to 500 characters)</label>
              <input
                id={fieldId}
                type="text"
                maxLength={500}
                value={props.reason}
                onChange={(e) => props.onReason(e.target.value)}
              />
              <p className="buttons">
                <button type="button" onClick={props.onReject} disabled={props.busy || props.reason.trim().length < 1}>
                  Send rejection
                </button>{" "}
                <button type="button" onClick={props.onCancel} disabled={props.busy}>
                  Cancel
                </button>
              </p>
            </div>
          )}
        </>
      )}
      {answer && (
        <p role={answer.ok ? "status" : "alert"} className="banner">
          {answer.text}
        </p>
      )}
    </div>
  );
}
