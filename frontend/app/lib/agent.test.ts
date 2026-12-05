import { describe, expect, it } from "vitest";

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
} from "./agent";
import {
  approved,
  completedRun,
  failedRun,
  modelUnreachableRun,
  pendingHold,
  pendingTriage,
  runningRun,
  watchingRun,
  waitingTriage,
} from "../../tests/fixtures/agent";

describe("step words", () => {
  it.each([
    ["detect", "Detect"],
    ["gather", "Gather evidence"],
    ["classify", "Classify"],
    ["recommend", "Recommend"],
    ["decision", "Decision"],
    ["action_result", "Action result"],
    ["note", "Note"],
  ])("names %s as %s", (kind, words) => expect(stepKindWords(kind)).toBe(words));

  it("says who answered, in text", () => {
    expect(sourceWords({ source: "rules", model: null })).toBe("Rules");
    expect(sourceWords({ source: "model", model: "granite3.3:2b" })).toBe("Model: granite3.3:2b");
  });

  it("says the confidence in words", () => {
    expect(confidenceWords("high")).toBe("High confidence");
    expect(confidenceWords("low")).toBe("Low confidence");
    expect(confidenceWords(null)).toBe("No confidence stated");
  });

  it("gives plain-words reasons for a fallback", () => {
    expect(fallbackWords("reasoning_contradiction", "failover")).toBe(
      "the model's wording contradicted a stored fact (whether failover happened), so the rules text is shown",
    );
    expect(fallbackWords("model_unreachable")).toBe("the model was unreachable, so rules answered");
    expect(fallbackWords(null)).toBe("");
  });

  it("formats the time taken", () => {
    expect(durationWords(0)).toBe("under 1 ms");
    expect(durationWords(30)).toBe("30 ms");
    expect(durationWords(3263)).toBe("3.3 seconds");
  });
});

describe("action words", () => {
  it("titles each allowlisted kind", () => {
    expect(actionTitle({ kind: "triage_incident", params: {} })).toBe("Triage the incident");
    expect(actionTitle(pendingHold)).toBe("Hold Processor A for 10 minutes");
    expect(actionTitle({ kind: "redrive_payments", params: { payments: 8 } })).toBe("Re-drive 8 payments");
    expect(actionTitle({ kind: "resolve_incident", params: {} })).toBe("Resolve the incident");
  });

  it("names every status in words", () => {
    expect(actionStatusWords("pending")).toBe("Waiting for your approval");
    expect(actionStatusWords("executed")).toBe("Done");
    expect(actionStatusWords("failed")).toBe("Failed");
    expect(actionStatusWords("rejected")).toBe("Rejected");
    expect(actionStatusWords("expired")).toBe("Expired");
  });

  it("says the result in plain words", () => {
    expect(actionResultWords(approved.body)).toBe("The incident is now triaged (2026-11-16 02:58:07Z).");
    expect(
      actionResultWords({
        ...pendingHold,
        status: "executed",
        result: { hold_id: "x", processor: "A", minutes: 10, starts_at: "x", ends_at: "2026-11-16T03:28:11.000Z" },
      }),
    ).toBe("Processor A held until 2026-11-16 03:28:11Z.");
    expect(
      actionResultWords({ ...pendingTriage, kind: "redrive_payments", status: "executed", result: { redriven: 1 } }),
    ).toBe("1 payment re-driven.");
    expect(actionResultWords({ ...pendingTriage, status: "failed", result: { error: "boom" } })).toBe("Failed: boom.");
    expect(actionResultWords({ ...pendingTriage, status: "rejected", decision_reason: "too risky" })).toBe(
      "Rejected with the reason: too risky.",
    );
    expect(actionResultWords({ ...pendingTriage, status: "expired", decision_reason: "expired" })).toBe(
      "Expired: the 30-minute window passed or the action was no longer allowed.",
    );
    expect(actionResultWords(pendingTriage)).toBe("");
  });
});

describe("run state", () => {
  it("has its own text for every run state", () => {
    expect(runState(null, [])).toEqual({ key: "idle", text: "No open incident: the agent is idle" });
    expect(runState(runningRun, runningRun.actions)).toEqual({ key: "running", text: "Investigating" });
    expect(runState(waitingTriage, waitingTriage.actions)).toEqual({
      key: "waiting_approval",
      text: "Waiting for your approval",
    });
    expect(runState(watchingRun, watchingRun.actions)).toEqual({
      key: "watching",
      text: "Watching: checking again shortly",
    });
    expect(runState(completedRun, completedRun.actions).text).toBe("Completed: the incident is resolved");
    expect(runState(failedRun, failedRun.actions).text).toBe("Failed: the agent could not finish this run");
  });

  it("says when the model could not answer", () => {
    expect(modelFallbackWords(waitingTriage.steps)).toBeNull();
    expect(modelFallbackWords(modelUnreachableRun.steps)).toBe("The model was unreachable, so the rules answered.");
  });
});
