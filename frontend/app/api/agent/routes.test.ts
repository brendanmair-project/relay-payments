// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as approve from "./runs/[id]/actions/[actionId]/approve/route";
import * as reject from "./runs/[id]/actions/[actionId]/reject/route";
import { GET as getRun } from "./runs/[id]/route";
import { GET as getRuns } from "./runs/route";
import { GET as getHolds } from "../routing/holds/route";
import * as lift from "../routing/holds/[id]/lift/route";
import {
  HOLD_ID,
  RUN_ID,
  TRIAGE_ACTION_ID,
  approveAgainConflict,
  approved,
  rejected,
  runsList,
  waitingTriage,
} from "../../../tests/fixtures/agent";

const SENTINEL = "relay-test-sentinel";
const fetchMock = vi.fn();
const approveParams = { params: Promise.resolve({ id: RUN_ID, actionId: TRIAGE_ACTION_ID }) };
const runParams = { params: Promise.resolve({ id: RUN_ID }) };
const holdParams = { params: Promise.resolve({ id: HOLD_ID }) };

const upstreamJson = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

beforeEach(() => {
  vi.stubEnv("API_URL", "http://api.test:8000");
  vi.stubEnv("RELAY_API_KEY", SENTINEL);
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

function lastCall() {
  const [url, init] = fetchMock.mock.calls.at(-1)!;
  return { url: String(url), init: (init ?? {}) as RequestInit };
}

function post(path: string, headers: Record<string, string>, body: unknown = {}) {
  return new Request(`http://localhost:3000${path}`, {
    method: "POST",
    headers: { "content-type": "application/json", host: "localhost:3000", ...headers },
    body: JSON.stringify(body),
  });
}

const SAME = { "sec-fetch-site": "same-origin" };
const approvePath = `/api/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/approve`;
const rejectPath = `/api/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/reject`;
const liftPath = `/api/routing/holds/${HOLD_ID}/lift`;

describe("GET /api/agent/runs", () => {
  it("passes only incident_id and status, with the key", async () => {
    fetchMock.mockResolvedValue(upstreamJson(runsList));
    const res = await getRuns(
      new Request("http://localhost:3000/api/agent/runs?incident_id=abc&status=waiting&limit=1&x=y"),
    );
    expect(res.status).toBe(200);
    expect(lastCall().url).toBe("http://api.test:8000/agent/runs?incident_id=abc&status=waiting");
    expect(new Headers(lastCall().init.headers).get("x-api-key")).toBe(SENTINEL);
    expect(await res.json()).toEqual(runsList);
  });

  it("sends no query string when none is given", async () => {
    fetchMock.mockResolvedValue(upstreamJson(runsList));
    await getRuns(new Request("http://localhost:3000/api/agent/runs"));
    expect(lastCall().url).toBe("http://api.test:8000/agent/runs");
  });
});

describe("GET /api/agent/runs/[id]", () => {
  it("passes after_seq and nothing else", async () => {
    fetchMock.mockResolvedValue(upstreamJson(waitingTriage));
    const res = await getRun(new Request(`http://localhost:3000/x?after_seq=8&other=1`), runParams);
    expect(res.status).toBe(200);
    expect(lastCall().url).toBe(`http://api.test:8000/agent/runs/${RUN_ID}?after_seq=8`);
  });

  it("answers 404 for an id that is not a UUID and calls nothing", async () => {
    const res = await getRun(new Request("http://localhost:3000/x"), { params: Promise.resolve({ id: "../health" }) });
    expect(res.status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("POST approve", () => {
  it("forwards a same-origin POST with the key and returns the action", async () => {
    fetchMock.mockResolvedValue(upstreamJson(approved.body));
    const res = await approve.POST(post(approvePath, SAME), approveParams);
    expect(res.status).toBe(200);
    const { url, init } = lastCall();
    expect(url).toBe(`http://api.test:8000/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/approve`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ decided_by: "console" });
    expect(new Headers(init.headers).get("x-api-key")).toBe(SENTINEL);
  });

  it("accepts an Origin equal to the app's own origin", async () => {
    fetchMock.mockResolvedValue(upstreamJson(approved.body));
    expect((await approve.POST(post(approvePath, { origin: "http://localhost:3000" }), approveParams)).status).toBe(
      200,
    );
  });

  it.each([
    ["cross-site", { "sec-fetch-site": "cross-site" }],
    ["same-site", { "sec-fetch-site": "same-site" }],
    ["foreign Origin", { origin: "http://evil.example" }],
    ["no origin information", {}],
  ])("rejects %s with 403 and calls nothing", async (_n, headers) => {
    const res = await approve.POST(post(approvePath, headers), approveParams);
    expect(res.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("answers 404 for ids that are not UUIDs and calls nothing", async () => {
    const bad = { params: Promise.resolve({ id: RUN_ID, actionId: "../../x" }) };
    expect((await approve.POST(post(approvePath, SAME), bad)).status).toBe(404);
    const bad2 = { params: Promise.resolve({ id: "nope", actionId: TRIAGE_ACTION_ID }) };
    expect((await approve.POST(post(approvePath, SAME), bad2)).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("passes the captured 409 through unchanged", async () => {
    fetchMock.mockResolvedValue(upstreamJson(approveAgainConflict.body, 409));
    const res = await approve.POST(post(approvePath, SAME), approveParams);
    expect(res.status).toBe(409);
    expect(await res.json()).toEqual(approveAgainConflict.body);
  });

  it("exports only POST", () => {
    const mod = approve as Record<string, unknown>;
    expect([mod.GET, mod.PUT, mod.DELETE, mod.PATCH]).toEqual([undefined, undefined, undefined, undefined]);
  });
});

describe("POST reject", () => {
  it("forwards the reason with the key", async () => {
    fetchMock.mockResolvedValue(upstreamJson(rejected.body));
    const res = await reject.POST(post(rejectPath, SAME, { reason: "  too risky  " }), approveParams);
    expect(res.status).toBe(200);
    const { url, init } = lastCall();
    expect(url).toBe(`http://api.test:8000/agent/runs/${RUN_ID}/actions/${TRIAGE_ACTION_ID}/reject`);
    expect(JSON.parse(String(init.body))).toEqual({ reason: "too risky" });
    expect(new Headers(init.headers).get("x-api-key")).toBe(SENTINEL);
  });

  it.each([
    ["missing", {}],
    ["blank", { reason: "   " }],
    ["not text", { reason: 5 }],
    ["over 500 characters", { reason: "x".repeat(501) }],
  ])("rejects a %s reason with 422 and calls nothing", async (_n, body) => {
    const res = await reject.POST(post(rejectPath, SAME, body), approveParams);
    expect(res.status).toBe(422);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("accepts a reason of exactly 500 characters", async () => {
    fetchMock.mockResolvedValue(upstreamJson(rejected.body));
    expect((await reject.POST(post(rejectPath, SAME, { reason: "x".repeat(500) }), approveParams)).status).toBe(200);
  });

  it("answers 400 for a body that is not JSON", async () => {
    const req = new Request(`http://localhost:3000${rejectPath}`, {
      method: "POST",
      headers: { host: "localhost:3000", ...SAME },
      body: "not json",
    });
    expect((await reject.POST(req, approveParams)).status).toBe(400);
  });

  it("rejects a cross-site POST with 403", async () => {
    const res = await reject.POST(post(rejectPath, { "sec-fetch-site": "cross-site" }, { reason: "x" }), approveParams);
    expect(res.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("exports only POST", () => {
    expect((reject as Record<string, unknown>).GET).toBeUndefined();
  });
});

describe("routing holds routes", () => {
  it("GET /api/routing/holds forwards with the key", async () => {
    fetchMock.mockResolvedValue(upstreamJson({ active: [], ended: [] }));
    const res = await getHolds();
    expect(res.status).toBe(200);
    expect(lastCall().url).toBe("http://api.test:8000/routing/holds");
    expect(new Headers(lastCall().init.headers).get("x-api-key")).toBe(SENTINEL);
  });

  it("POST lift forwards a same-origin POST", async () => {
    fetchMock.mockResolvedValue(upstreamJson({ id: HOLD_ID }));
    const res = await lift.POST(post(liftPath, SAME), holdParams);
    expect(res.status).toBe(200);
    const { url, init } = lastCall();
    expect(url).toBe(`http://api.test:8000/routing/holds/${HOLD_ID}/lift`);
    expect(JSON.parse(String(init.body))).toEqual({ lifted_by: "console" });
  });

  it("POST lift rejects a cross-site request and a bad id", async () => {
    expect((await lift.POST(post(liftPath, { "sec-fetch-site": "cross-site" }), holdParams)).status).toBe(403);
    expect((await lift.POST(post(liftPath, SAME), { params: Promise.resolve({ id: "x/../y" }) })).status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("POST lift exports only POST", () => {
    expect((lift as Record<string, unknown>).GET).toBeUndefined();
  });
});

describe("the key never reaches the browser", () => {
  it("is in no response body or header of any agent or routing route", async () => {
    const answers: Response[] = [];
    fetchMock.mockImplementation(async () => upstreamJson({ ok: true }));
    answers.push(await getRuns(new Request("http://localhost:3000/api/agent/runs")));
    answers.push(await getRun(new Request("http://localhost:3000/x"), runParams));
    answers.push(await approve.POST(post(approvePath, SAME), approveParams));
    answers.push(await reject.POST(post(rejectPath, SAME, { reason: "r" }), approveParams));
    answers.push(await getHolds());
    answers.push(await lift.POST(post(liftPath, SAME), holdParams));
    fetchMock.mockRejectedValue(new TypeError(`fetch failed ${SENTINEL}`));
    answers.push(await getRuns(new Request("http://localhost:3000/api/agent/runs")));
    answers.push(await approve.POST(post(approvePath, SAME), approveParams));
    expect(answers.length).toBe(8);
    for (const res of answers) {
      expect(await res.text()).not.toContain(SENTINEL);
      expect([...res.headers.values()].join("\n")).not.toContain(SENTINEL);
      expect(res.headers.get("cache-control")).toBe("no-store");
    }
  });
});
