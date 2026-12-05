import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AgentPanel from "./AgentPanel";
import type { AgentRunDetail } from "./lib/agent";
import {
  INCIDENT_ID,
  RUN_ID,
  TRIAGE_ACTION_ID,
  approveAgainConflict,
  approved,
  completedRun,
  expiredRun,
  failedRun,
  modelUnreachableRun,
  afterReject,
  rejected,
  runningRun,
  waitingHold,
  waitingTriage,
  watchingRun,
} from "../tests/fixtures/agent";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

// What the console's server routes answer; each test sets the run and the next poll sees it.
const server = {
  run: waitingTriage as AgentRunDetail | null,
  post: null as { status: number; body: unknown } | null,
  detailCalls: [] as string[],
  posts: [] as { url: string; body: unknown }[],
};
const fetchMock = vi.fn();

function listItem(run: AgentRunDetail) {
  const { steps, actions, ...rest } = run;
  return {
    ...rest,
    step_count: steps.length,
    pending_action_count: actions.filter((a) => a.status === "pending").length,
  };
}

beforeEach(() => {
  server.run = waitingTriage;
  server.post = null;
  server.detailCalls = [];
  server.posts = [];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method === "POST") {
      server.posts.push({ url, body: JSON.parse(String(init?.body ?? "null")) });
      return json(server.post!.body, server.post!.status);
    }
    if (url.startsWith("/api/agent/runs?")) return json({ items: server.run ? [listItem(server.run)] : [] });
    if (url === "/api/agent/runs")
      return json({ items: server.run && !server.run.is_final ? [listItem(server.run)] : [] });
    if (url.startsWith(`/api/agent/runs/${RUN_ID}`)) {
      server.detailCalls.push(url);
      const after = Number(new URL(url, "http://x").searchParams.get("after_seq") ?? 0);
      return json({ ...server.run, steps: server.run!.steps.filter((s) => s.seq > after) });
    }
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const panel = (props: { incidentId?: string; intervalMs?: number; onDecision?: () => void } = {}) =>
  render(<AgentPanel incidentId={INCIDENT_ID} intervalMs={20} {...props} />);

describe("AgentPanel states, each with its own text", () => {
  it("says the agent is idle when there is no open incident", async () => {
    server.run = null;
    panel({ incidentId: undefined });
    expect(await screen.findByText("No open incident: the agent is idle")).toBeInTheDocument();
  });

  it("goes back to idle on the console home when the followed run completes", async () => {
    panel({ incidentId: undefined });
    await screen.findByRole("button", { name: "Approve" });
    server.run = completedRun;
    expect(await screen.findByText("No open incident: the agent is idle")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Agent steps" })).toBeNull();
  });

  it("says no run has started yet for an incident that has none", async () => {
    server.run = null;
    panel();
    expect(await screen.findByText(/no agent run yet for this incident/i)).toBeInTheDocument();
  });

  it("says Investigating while the run is running", async () => {
    server.run = runningRun;
    panel();
    expect(await screen.findByText("Investigating")).toBeInTheDocument();
  });

  it("says Waiting for your approval when an action is pending", async () => {
    panel();
    const status = await screen.findByRole("status", { name: "Agent status" });
    expect(status).toHaveTextContent("Waiting for your approval");
  });

  it("says Watching when it waits with no action to decide", async () => {
    server.run = watchingRun;
    panel();
    expect(await screen.findByText("Watching: checking again shortly")).toBeInTheDocument();
  });

  it("says Completed for a completed run", async () => {
    server.run = completedRun;
    panel();
    expect(await screen.findByText("Completed: the incident is resolved")).toBeInTheDocument();
  });

  it("says Failed for a failed run", async () => {
    server.run = failedRun;
    panel();
    expect(await screen.findByText("Failed: the agent could not finish this run")).toBeInTheDocument();
  });

  it("says when the model was unreachable and the rules answered", async () => {
    server.run = modelUnreachableRun;
    panel();
    expect(await screen.findByText("The model was unreachable, so the rules answered.")).toBeInTheDocument();
    expect(screen.getAllByText(/the model was unreachable, so rules answered/i).length).toBeGreaterThan(0);
  });

  it("shows an expired action as Expired with its reason", async () => {
    server.run = expiredRun;
    panel();
    const card = await screen.findByRole("group", { name: "Action: Triage the incident" });
    expect(within(card).getByText("Expired")).toBeInTheDocument();
    expect(card).toHaveTextContent("Expired: the 30-minute window passed or the action was no longer allowed.");
    expect(within(card).queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("shows a rejected action as Rejected with the reason, and the newer pending one", async () => {
    server.run = afterReject;
    panel();
    const rejectedCard = await screen.findByText("Rejected with the reason: Fixture: rejected to capture the shape.");
    expect(rejectedCard).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Approve" })).toHaveLength(1);
  });
});

describe("the step timeline", () => {
  it("lists each step with its kind in words, rationale, source, confidence and time taken", async () => {
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(waitingTriage.steps.length);
    expect(items[0]).toHaveTextContent("Detect");
    expect(items[1]).toHaveTextContent("Gather evidence");
    expect(items[1]).toHaveTextContent("25 linked payments (24 outage, 1 timeout)");
    expect(items[2]).toHaveTextContent("Classify");
    expect(items[2]).toHaveTextContent("Model: granite3.3:2b");
    expect(items[2]).toHaveTextContent("High confidence");
    expect(items[2]).toHaveTextContent("1.1 seconds");
    expect(items[3]).toHaveTextContent("Recommend");
    expect(items[3]).toHaveTextContent("Rules");
  });

  it("gives the plain-words reason when the model's wording was replaced", async () => {
    server.run = waitingHold;
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    const classify = within(list).getAllByRole("listitem")[8];
    expect(classify).toHaveTextContent("Why the rules answered");
    expect(classify).toHaveTextContent("the model's wording contradicted a stored fact (whether failover happened)");
  });

  it("polls with after_seq and appends only the new steps, then stops when the run is final", async () => {
    server.run = { ...waitingTriage, status: "running", steps: waitingTriage.steps.slice(0, 2), actions: [] };
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(2);
    server.run = waitingTriage;
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(4));
    expect(server.detailCalls.some((u) => u.endsWith("?after_seq=2"))).toBe(true);
    await waitFor(() => expect(server.detailCalls.some((u) => u.endsWith("?after_seq=4"))).toBe(true));
    server.run = completedRun;
    await screen.findByText("Completed: the incident is resolved");
    await new Promise((r) => setTimeout(r, 80));
    const calls = server.detailCalls.length;
    await new Promise((r) => setTimeout(r, 120));
    expect(server.detailCalls.length).toBe(calls);
  });

  it("keeps polling while the run waits, so a decision made elsewhere appears", async () => {
    panel();
    await screen.findByRole("button", { name: "Approve" });
    server.run = watchingRun;
    expect(await screen.findByText("Watching: checking again shortly")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });
});

describe("motion only for a new step, and never under reduced motion", () => {
  const original = window.matchMedia;
  afterEach(() => {
    window.matchMedia = original;
  });
  const media = (reduce: boolean) =>
    (window.matchMedia = ((q: string) => ({
      matches: reduce && q.includes("reduce"),
      media: q,
      addEventListener() {},
      removeEventListener() {},
    })) as unknown as typeof window.matchMedia);

  it("marks a step that arrives after the first load as new, and not the first ones", async () => {
    media(false);
    server.run = { ...waitingTriage, status: "running", steps: waitingTriage.steps.slice(0, 2), actions: [] };
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    expect(list.querySelectorAll(".step-new")).toHaveLength(0);
    server.run = waitingTriage;
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(4));
    expect(list.querySelectorAll(".step-new").length).toBeGreaterThan(0);
  });

  it("marks nothing as new when the visitor prefers reduced motion", async () => {
    media(true);
    server.run = { ...waitingTriage, status: "running", steps: waitingTriage.steps.slice(0, 2), actions: [] };
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    server.run = waitingTriage;
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(4));
    expect(list.querySelectorAll(".step-new")).toHaveLength(0);
  });
});

describe("the pending action", () => {
  it("leads with the rules sentence, then the labelled model wording below it", async () => {
    panel();
    const card = await screen.findByRole("group", { name: "Action: Triage the incident" });
    const rules = within(card).getByText(waitingTriage.actions[0].rationale);
    const label = within(card).getByText("The model's wording");
    const wording = within(card).getByText(waitingTriage.actions[0].model_wording!);
    expect(rules.compareDocumentPosition(label) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(label.compareDocumentPosition(wording) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card).toHaveTextContent("High confidence");
    expect(card).toHaveTextContent("Expires 2026-11-16 03:27:31Z");
    expect(card).toHaveTextContent("Waiting for your approval");
  });

  it("shows no model wording when there is none", async () => {
    server.run = waitingHold;
    panel();
    const card = await screen.findByRole("group", { name: "Action: Hold Processor A for 10 minutes" });
    expect(within(card).getByText(waitingHold.actions[1].rationale)).toBeInTheDocument();
    expect(within(card).queryByText("The model's wording")).toBeNull();
    expect(screen.getAllByText("The model's wording")).toHaveLength(1); // only the executed triage action keeps its own
  });

  it("approves through the console route and shows the result in plain words", async () => {
    server.post = approved;
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Done: The incident is now triaged (2026-11-16 02:58:07Z).")).toBeInTheDocument();
    expect(server.posts[0].url).toBe(`/api/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/approve`);
  });

  it("tells the page after an approval so it can reload what the action changed, and not after a refusal", async () => {
    const onDecision = vi.fn();
    server.post = approveAgainConflict;
    panel({ onDecision });
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await screen.findByText(/Refused: this action was no longer pending/);
    expect(onDecision).not.toHaveBeenCalled();
    server.post = approved;
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(onDecision).toHaveBeenCalledTimes(1));
  });

  it("says the action was no longer pending on the captured 409", async () => {
    server.post = approveAgainConflict;
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Refused: this action was no longer pending, so nothing ran.")).toBeInTheDocument();
  });

  it("says the action expired on a 409 action_expired", async () => {
    server.post = { status: 409, body: { error: { code: "action_expired", message: "x", correlation_id: "c" } } };
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(
      await screen.findByText("Refused: this action expired or is no longer allowed, so nothing ran."),
    ).toBeInTheDocument();
  });

  it("says it failed, with the reason, on a 409 action_failed", async () => {
    server.post = {
      status: 409,
      body: { error: { code: "action_failed", message: "the effect raised", correlation_id: "c" } },
    };
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("Failed: the effect raised")).toBeInTheDocument();
  });

  it("says so when the server cannot be reached", async () => {
    panel();
    const approve = await screen.findByRole("button", { name: "Approve" });
    fetchMock.mockImplementationOnce(async () => {
      throw new TypeError("network");
    });
    fireEvent.click(approve);
    expect(await screen.findByText("Failed: could not reach the server. Try again.")).toBeInTheDocument();
  });

  it("asks for a reason in a labelled field before rejecting, and sends it", async () => {
    server.post = rejected;
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    const field = screen.getByLabelText("Reason for rejecting (1 to 500 characters)");
    expect(field).toHaveAttribute("maxlength", "500");
    const send = screen.getByRole("button", { name: "Send rejection" });
    expect(send).toBeDisabled();
    fireEvent.change(field, { target: { value: "  Not now  " } });
    expect(send).toBeEnabled();
    fireEvent.click(send);
    expect(
      await screen.findByText("Rejected: the agent will not recommend this again for 30 minutes."),
    ).toBeInTheDocument();
    expect(server.posts[0]).toEqual({
      url: `/api/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/reject`,
      body: { reason: "Not now" },
    });
  });

  it("lets the person cancel a rejection", async () => {
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "Reject" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText(/Reason for rejecting/)).toBeNull();
    await act(async () => {});
    expect(server.posts).toHaveLength(0);
  });
});

// REL-72 review: which run the console home shows, how long it is there, and how it looks.
const OTHER_RUN = "11111111-2222-4333-8444-555555555555";
const THIRD_RUN = "66666666-7777-4888-8999-aaaaaaaaaaaa";

function serve(runs: () => AgentRunDetail[]) {
  fetchMock.mockImplementation(async (url: string) => {
    const all = runs();
    if (url === "/api/agent/runs") return json({ items: all.filter((r) => !r.is_final).map(listItem) });
    const id = all.find((r) => url.startsWith(`/api/agent/runs/${r.id}`));
    return id ? json(id) : json({}, 404);
  });
}
const watching = { ...watchingRun, id: OTHER_RUN, started_at: "2026-11-16T03:10:00.000Z" };

describe("the console home picks the run that needs a person first", () => {
  it("shows the run waiting for approval, not the newer one that is only watching", async () => {
    serve(() => [watching, waitingTriage]);
    panel({ incidentId: undefined });
    expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Agent status" })).toHaveTextContent("Waiting for your approval");
  });

  it("shows the oldest pending run first", async () => {
    const newer = { ...waitingTriage, id: THIRD_RUN, started_at: "2026-11-16T03:20:00.000Z" };
    serve(() => [newer, waitingTriage]);
    panel({ incidentId: undefined });
    await screen.findByRole("button", { name: "Approve" });
    expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith(`/api/agent/runs/${RUN_ID}`))).toBe(true);
    expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith(`/api/agent/runs/${THIRD_RUN}`))).toBe(false);
  });

  it("prefers a running run to a watching one", async () => {
    const running = { ...runningRun, id: THIRD_RUN, started_at: "2026-11-16T03:00:00.000Z" };
    serve(() => [watching, running]);
    panel({ incidentId: undefined });
    expect(await screen.findByText("Investigating")).toBeInTheDocument();
  });

  it("otherwise shows the most recent non-final run", async () => {
    const older = { ...watchingRun, id: THIRD_RUN, started_at: "2026-11-16T02:00:00.000Z" };
    serve(() => [watching, older]);
    panel({ incidentId: undefined });
    await screen.findByText("Watching: checking again shortly");
    expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith(`/api/agent/runs/${OTHER_RUN}`))).toBe(true);
    expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith(`/api/agent/runs/${THIRD_RUN}`))).toBe(false);
  });

  it("switches to a run that starts waiting for approval while it shows another", async () => {
    let runs: AgentRunDetail[] = [watching];
    serve(() => runs);
    panel({ incidentId: undefined });
    await screen.findByText("Watching: checking again shortly");
    runs = [watching, waitingTriage];
    expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
  });
});

describe("the console home keeps the panel short", () => {
  it("shows the recommendation and the latest 3 steps, and expands on request", async () => {
    server.run = waitingHold;
    panel({ incidentId: undefined });
    const list = await screen.findByRole("list", { name: "Agent steps" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    expect(list).toHaveTextContent("Recommend");
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
    const toggle = screen.getByRole("button", { name: "Show all 10 steps" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
    const less = screen.getByRole("button", { name: "Show only the latest 3 steps" });
    expect(less).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(less);
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
  });

  it("offers no toggle when there are 3 steps or fewer", async () => {
    server.run = { ...waitingTriage, steps: waitingTriage.steps.slice(0, 3) };
    panel({ incidentId: undefined });
    await screen.findByRole("list", { name: "Agent steps" });
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
  });

  it("keeps the full timeline on the incident page", async () => {
    server.run = waitingHold;
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
    expect(screen.queryByRole("button", { name: /Show all/ })).toBeNull();
  });
});

describe("the panel's look carries meaning in text", () => {
  it("heads the pending card with the recommended next step and makes Approve the primary button", async () => {
    panel();
    const card = await screen.findByRole("group", { name: "Action: Triage the incident" });
    expect(
      within(card).getByRole("heading", { name: "Recommended next step: Triage the incident" }),
    ).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Approve" })).toHaveClass("primary");
    expect(within(card).getByRole("button", { name: "Reject" })).not.toHaveClass("primary");
  });

  it("shows source and confidence as chips with their words, and a glyph class per step kind", async () => {
    panel();
    const list = await screen.findByRole("list", { name: "Agent steps" });
    const classify = within(list).getAllByRole("listitem")[2];
    const chips = [...classify.querySelectorAll(".chip")].map((c) => c.textContent);
    expect(chips).toEqual(["Model: granite3.3:2b", "High confidence"]);
    expect(classify.querySelector(".chip-conf-high")).not.toBeNull();
    expect(within(list).getAllByRole("listitem")[0]).toHaveClass("step-detect");
    expect(classify).toHaveClass("step-classify");
  });

  it("collapses a decided action to one line with its why behind a disclosure", async () => {
    server.run = waitingHold;
    panel();
    const done = await screen.findByRole("group", { name: "Action: Triage the incident" });
    expect(done).toHaveClass("action-decided");
    expect(done).toHaveTextContent("Done");
    expect(done).toHaveTextContent("The incident is now triaged (2026-11-16 02:58:07Z).");
    expect(done.querySelector("details")).not.toBeNull();
    expect(done.querySelector("details")).not.toHaveAttribute("open");
    expect(within(done).queryByRole("button")).toBeNull();
  });
});
