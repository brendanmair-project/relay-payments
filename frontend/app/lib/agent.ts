// Types and plain-words helpers for the agent panel and the operations dashboard (REL-72).
import { FALLBACK_WORDS, formatTime } from "./format";

export type AgentStep = {
  seq: number;
  attempt: number;
  kind: string;
  inputs: Record<string, unknown>;
  output: Record<string, unknown>;
  rationale: string;
  source: "rules" | "model";
  model: string | null;
  fallback_reason: string | null;
  confidence: string | null;
  duration_ms: number;
  created_at: string;
};

export type AgentAction = {
  id: string;
  kind: string;
  params: Record<string, unknown>;
  status: string;
  is_final: boolean;
  rationale: string;
  confidence: string | null;
  proposed_at: string;
  expires_at: string;
  decided_at: string | null;
  decided_by: string | null;
  decision_reason: string | null;
  executed_at: string | null;
  result: Record<string, unknown> | null;
  model_wording: string | null;
};

export type AgentRun = {
  id: string;
  incident_id: string;
  status: string;
  is_final: boolean;
  attempt: number;
  lease_expires_at: string | null;
  severity: string | null;
  cause: string | null;
  confidence: string | null;
  started_at: string;
  finished_at: string | null;
};

export type AgentRunDetail = AgentRun & { steps: AgentStep[]; actions: AgentAction[] };
export type AgentRunListItem = AgentRun & { step_count: number; pending_action_count: number };

export type Hold = {
  id: string;
  processor: string;
  starts_at: string;
  ends_at: string;
  lifted_at: string | null;
  lifted_by: string | null;
  action_id: string | null;
  created_at: string;
  is_active: boolean;
};

export type RunStateKey = "idle" | "running" | "waiting_approval" | "watching" | "completed" | "failed";

const STEP_KINDS: Record<string, string> = {
  detect: "Detect",
  gather: "Gather evidence",
  classify: "Classify",
  recommend: "Recommend",
  decision: "Decision",
  action_result: "Action result",
  note: "Note",
};

export function stepKindWords(kind: string): string {
  return STEP_KINDS[kind] ?? kind;
}

export function confidenceWords(confidence: string | null): string {
  return confidence ? `${confidence.charAt(0).toUpperCase()}${confidence.slice(1)} confidence` : "No confidence stated";
}

/** Who answered, as text: "Rules" or "Model: <name>". */
export function sourceWords(step: Pick<AgentStep, "source" | "model">): string {
  return step.source === "model" ? `Model: ${step.model ?? "unknown"}` : "Rules";
}

const AGENT_FALLBACK: Record<string, string> = {
  severity_mismatch: "the model's severity disagreed with the rules, so the rules answer is shown",
  cause_mismatch: "the model's cause disagreed with the rules, so the rules answer is shown",
  model_unreachable: "the model was unreachable, so rules answered",
  model_timeout: "the model took too long to answer, so rules answered",
  model_error: "the model returned an error, so rules answered",
  no_linked_events: "no failed payments were linked to this incident, so the model was not asked",
};

const CONTRADICTED: Record<string, string> = {
  failover: "whether failover happened",
  recovery: "whether recovery was recorded",
  processor: "which processor failed",
  count: "a stored count",
  both_processors: "whether both processors were down",
};

/** A stored fallback_reason (and, for a fact check, the contradicted fact) in plain words; "" when there is none. */
export function fallbackWords(reason: string | null, contradicted?: unknown): string {
  if (!reason) return "";
  if (reason === "reasoning_contradiction") {
    const fact = typeof contradicted === "string" ? (CONTRADICTED[contradicted] ?? contradicted) : null;
    return `the model's wording contradicted a stored fact${fact ? ` (${fact})` : ""}, so the rules text is shown`;
  }
  return AGENT_FALLBACK[reason] ?? FALLBACK_WORDS[reason] ?? reason;
}

export function durationWords(ms: number): string {
  if (ms < 1) return "under 1 ms";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} seconds`;
}

export function actionTitle(action: Pick<AgentAction, "kind" | "params">): string {
  const p = action.params;
  switch (action.kind) {
    case "triage_incident":
      return "Triage the incident";
    case "resolve_incident":
      return "Resolve the incident";
    case "hold_processor":
      return `Hold Processor ${String(p.processor ?? "?")} for ${String(p.minutes ?? "?")} minutes`;
    case "redrive_payments": {
      const n = Number(p.payments ?? 0);
      return `Re-drive ${n} ${n === 1 ? "payment" : "payments"}`;
    }
    default:
      return action.kind;
  }
}

const ACTION_STATUS: Record<string, string> = {
  pending: "Waiting for your approval",
  executed: "Done",
  failed: "Failed",
  rejected: "Rejected",
  expired: "Expired",
};

export function actionStatusWords(status: string): string {
  return ACTION_STATUS[status] ?? status;
}

/** What a decided action did, in plain words; "" while it is still pending. */
export function actionResultWords(action: AgentAction): string {
  const r = action.result ?? {};
  switch (action.status) {
    case "executed": {
      if (action.kind === "hold_processor")
        return `Processor ${String(r.processor ?? "?")} held until ${formatTime(String(r.ends_at ?? ""))}.`;
      if (action.kind === "redrive_payments") {
        const n = Number(r.redriven ?? 0);
        return `${n} ${n === 1 ? "payment" : "payments"} re-driven.`;
      }
      const state = action.kind === "resolve_incident" ? "resolved" : "triaged";
      return `The incident is now ${state} (${formatTime(String(r.at ?? action.executed_at ?? ""))}).`;
    }
    case "failed":
      return `Failed: ${String(r.error ?? "the action could not run")}.`;
    case "rejected":
      return action.decision_reason ? `Rejected with the reason: ${action.decision_reason}.` : "Rejected.";
    case "expired":
      return "Expired: the 30-minute window passed or the action was no longer allowed.";
    default:
      return "";
  }
}

/** The run's state as a key and the words for it; the console never shows a state by colour alone. */
export function runState(
  run: Pick<AgentRun, "status"> | null,
  actions: AgentAction[],
): { key: RunStateKey; text: string } {
  return runStateFromCount(run, actions.filter((a) => a.status === "pending").length);
}

/** The same, from the run list's `pending_action_count` (the dashboard does not load every run in full). */
export function runStateFromCount(
  run: Pick<AgentRun, "status"> | null,
  pending: number,
): { key: RunStateKey; text: string } {
  if (!run) return { key: "idle", text: "No open incident: the agent is idle" };
  switch (run.status) {
    case "running":
      return { key: "running", text: "Investigating" };
    case "waiting":
      return pending > 0
        ? { key: "waiting_approval", text: "Waiting for your approval" }
        : { key: "watching", text: "Watching: checking again shortly" };
    case "completed":
      return { key: "completed", text: "Completed: the incident is resolved" };
    default:
      return { key: "failed", text: "Failed: the agent could not finish this run" };
  }
}

const MODEL_TROUBLE = new Set(["model_unreachable", "model_timeout", "model_error"]);

/** Plain words when the model could not answer in some step, else null. */
export function modelFallbackWords(steps: AgentStep[]): string | null {
  const reasons = new Set(
    steps.map((s) => s.fallback_reason).filter((r): r is string => r !== null && MODEL_TROUBLE.has(r)),
  );
  if (reasons.size === 0) return null;
  if (reasons.has("model_unreachable")) return "The model was unreachable, so the rules answered.";
  if (reasons.has("model_timeout")) return "The model took too long, so the rules answered.";
  return "The model returned an error, so the rules answered.";
}
