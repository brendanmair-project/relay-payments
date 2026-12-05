// Fixtures for the agent panel and the operations dashboard (REL-72). The JSON files in ./agent are real API responses
// captured on 2026-11-16 from a live outage story (lesson L-065: no invented shapes); synthetic ids and times only.
// The derived runs below change one field of a captured run so each console state has its own fixture; the hold is
// built from the Hold table in docs/architecture/api-contract.md because the capture had none.
import type { AgentAction, AgentRunDetail, AgentRunListItem, Hold } from "../../app/lib/agent";
import type { Incident } from "../../app/lib/types";
import approveAgain409 from "./agent/approve-again-409.json";
import approveResponse from "./agent/approve-response.json";
import holdsEmptyJson from "./agent/holds.json";
import incidentsListJson from "./agent/incidents-list.json";
import rejectResponse from "./agent/reject-response.json";
import runAfterReject from "./agent/run-after-reject.json";
import runAfterSeq8 from "./agent/run-after-seq-8.json";
import runWaitingSecond from "./agent/run-waiting-second.json";
import runWaitingTriage from "./agent/run-waiting-triage.json";
import runsListJson from "./agent/runs-list.json";

export const RUN_ID = "63918067-5508-4184-8887-02c5ab58e942";
export const INCIDENT_ID = "9b554c8a-75c7-4853-b2f1-52832259cf67";
export const TRIAGE_ACTION_ID = "c2a3dc76-bf5d-4ec2-a058-f3ecbf8bdffe";
export const HOLD_ACTION_ID = "5d893e47-6588-4171-af0e-ca5d510e1ecf";
export const REJECTED_HOLD_ACTION_ID = "e939ae0f-20b1-4a12-a9e8-4614b0fc4c5b";
export const HOLD_ID = "0a8d7c61-5b34-4f0e-9a7d-3c2b1e4f5a60";

/** The run with a triage recommendation waiting; the model's wording passed the fact check. */
export const waitingTriage = runWaitingTriage as unknown as AgentRunDetail;
/** After the triage was approved: a hold is waiting and its model wording was dropped (`reasoning_contradiction`). */
export const waitingHold = runWaitingSecond as unknown as AgentRunDetail;
/** The capture that shows the bug fixed in REL-72: a rejected hold, then the same hold proposed again. */
export const afterReject = runAfterReject as unknown as AgentRunDetail;
/** The poll answer for `after_seq=8`: only steps 9 to 15, all actions. */
export const afterSeq8 = runAfterSeq8 as unknown as AgentRunDetail;
export const runsList = runsListJson as unknown as { items: AgentRunListItem[] };
export const incidentsList = incidentsListJson as unknown as { items: Incident[] };
export const holdsEmpty = holdsEmptyJson as unknown as { active: Hold[]; ended: Hold[] };
export const approved = approveResponse as unknown as { status: number; body: AgentAction };
export const approveAgainConflict = approveAgain409 as unknown as { status: number; body: unknown };
export const rejected = rejectResponse as unknown as { status: number; body: AgentAction };

export const pendingTriage = waitingTriage.actions[0];
export const pendingHold = waitingHold.actions[1];

/** The run while the agent is still working: the first three steps, no action yet. */
export const runningRun: AgentRunDetail = {
  ...waitingTriage,
  status: "running",
  severity: null,
  cause: null,
  confidence: null,
  steps: waitingTriage.steps.slice(0, 2),
  actions: [],
};

/** A waiting run that has no action to decide: the agent checks again shortly. */
export const watchingRun: AgentRunDetail = {
  ...waitingTriage,
  actions: [{ ...pendingTriage, status: "executed", is_final: true }],
};

export const completedRun: AgentRunDetail = {
  ...waitingTriage,
  status: "completed",
  is_final: true,
  finished_at: "2026-11-16T03:10:00.000Z",
  actions: [{ ...pendingTriage, status: "executed", is_final: true }],
};

export const failedRun: AgentRunDetail = {
  ...waitingTriage,
  status: "failed",
  is_final: true,
  finished_at: "2026-11-16T03:10:00.000Z",
  actions: [],
};

/** A step of the run whose model was unreachable: the rules answered. */
export const modelUnreachableRun: AgentRunDetail = {
  ...waitingTriage,
  steps: waitingTriage.steps.map((s) =>
    s.kind === "classify" ? { ...s, source: "rules", model: null, fallback_reason: "model_unreachable" } : s,
  ),
};

export const expiredRun: AgentRunDetail = {
  ...waitingTriage,
  actions: [
    {
      ...pendingTriage,
      status: "expired",
      is_final: true,
      decision_reason: "expired",
      decided_at: "2026-11-16T03:27:31.346Z",
    },
  ],
};

export const hold: Hold = {
  id: HOLD_ID,
  processor: "A",
  starts_at: "2026-11-16T03:18:20.000Z",
  ends_at: "2026-11-16T03:28:20.000Z",
  lifted_at: null,
  lifted_by: null,
  action_id: HOLD_ACTION_ID,
  created_at: "2026-11-16T03:18:20.000Z",
  is_active: true,
};

export const holdsActive = { active: [hold], ended: [] as Hold[] };

/** The run list as the dashboard sees it: this run is waiting with one pending action. */
export const listWaiting = runsList;
export const listRunning = {
  items: [{ ...runsList.items[0], status: "running", pending_action_count: 0 }],
};
