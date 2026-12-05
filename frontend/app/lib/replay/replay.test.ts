// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { ReplayClock } from "./clock";
import { lookup, urlKey, type ReplayDoc } from "./format";
import { createReplayFetch, segmentFileUrl } from "./shim";

const RUN_IDLE = {
  state: "idle",
  phase: null,
  sent: 0,
  total: 25,
  switches: [],
  started_at: null,
  finished_at: null,
  error_code: null,
};
const RUN_ON = { ...RUN_IDLE, state: "running", phase: "baseline", started_at: "2026-11-17T10:00:00.000Z" };
const RUN_END = { ...RUN_ON, state: "finished", sent: 25 };

const doc: ReplayDoc = {
  format: "relay-replay/1",
  synthetic: true,
  seed: 66,
  rate: 4,
  path: "rules",
  recorded_at: "2026-11-17T10:00:00Z",
  duration_ms: 10_000,
  approvals: { scripted: true, delay_ms: 5000 },
  actions: { "POST /api/demo/run": { status: 202, body: RUN_ON } },
  series: {
    "/api/demo/run": [
      { t_ms: 0, status: 200, body: RUN_IDLE },
      { t_ms: 1000, status: 200, body: RUN_ON },
      { t_ms: 8000, status: 200, body: RUN_END },
    ],
    "/api/payments?limit=20": [{ t_ms: 2000, status: 200, body: { items: [{ id: "p1" }], next_cursor: null } }],
    "/api/payments/p1": [{ t_ms: 2000, status: 200, body: { id: "p1" } }],
    "/api/payments/p1/explanation": [
      { t_ms: 0, status: 404, body: { error: { code: "not_found" } } },
      { t_ms: 6000, status: 200, body: { payment_id: "p1", text: "Declined" } },
    ],
    "/api/analytics": [{ t_ms: 0, status: 200, body: { figures: [] } }],
  },
};

function setup() {
  let wall = 1_000_000;
  const clock = new ReplayClock(() => wall);
  clock.setDuration(doc.duration_ms);
  const passthrough = vi.fn(async () => new Response("real", { status: 200 }));
  const replayFetch = createReplayFetch({ load: async () => doc, clock, passthrough });
  return { clock, passthrough, replayFetch, advance: (ms: number) => (wall += ms) };
}

describe("urlKey", () => {
  it("drops the clock-built and incremental parameters and sorts the rest", () => {
    expect(urlKey("/api/analytics?from=2026-01-01T00:00:00Z&to=2026-01-02T00:00:00Z")).toBe("/api/analytics");
    expect(urlKey("/api/agent/runs/abc?after_seq=4")).toBe("/api/agent/runs/abc");
    expect(urlKey("/api/payments?limit=20")).toBe("/api/payments?limit=20");
    expect(urlKey("/api/x?b=2&a=1&to=3")).toBe("/api/x?a=1&b=2");
  });
});

describe("lookup", () => {
  it("answers the latest record at or before the time", () => {
    expect(lookup(doc, "/api/demo/run", 0)?.body).toEqual(RUN_IDLE);
    expect(lookup(doc, "/api/demo/run", 999)?.body).toEqual(RUN_IDLE);
    expect(lookup(doc, "/api/demo/run", 1000)?.body).toEqual(RUN_ON);
    expect(lookup(doc, "/api/demo/run", 7999)?.body).toEqual(RUN_ON);
    expect(lookup(doc, "/api/demo/run", 99_999)?.body).toEqual(RUN_END);
  });
  it("answers nothing before the first record or for an unknown route", () => {
    expect(lookup(doc, "/api/payments?limit=20", 1999)).toBeNull();
    expect(lookup(doc, "/api/nope", 5000)).toBeNull();
  });
  it("falls back to the same path with another query", () => {
    expect(lookup(doc, "/api/payments?limit=50", 3000)?.status).toBe(200);
  });
});

describe("ReplayClock", () => {
  it("stays at zero until started, then follows the wall clock", () => {
    let wall = 0;
    const clock = new ReplayClock(() => wall);
    clock.setDuration(10_000);
    wall = 500;
    expect(clock.state).toBe("idle");
    expect(clock.position()).toBe(0);
    clock.start();
    wall = 1700;
    expect(clock.state).toBe("playing");
    expect(clock.position()).toBe(1200);
  });
  it("pauses, resumes, doubles the speed and restarts", () => {
    let wall = 0;
    const clock = new ReplayClock(() => wall);
    clock.setDuration(10_000);
    clock.start();
    wall = 1000;
    clock.pause();
    wall = 5000;
    expect(clock.position()).toBe(1000);
    expect(clock.state).toBe("paused");
    clock.resume();
    clock.setSpeed(2);
    wall = 6000;
    expect(clock.position()).toBe(3000);
    clock.restart();
    expect(clock.state).toBe("idle");
    expect(clock.position()).toBe(0);
  });
  it("ends at the duration and can be parked there", () => {
    let wall = 0;
    const clock = new ReplayClock(() => wall);
    clock.setDuration(4000);
    clock.start();
    wall = 99_000;
    expect(clock.position()).toBe(4000);
    expect(clock.state).toBe("ended");
    clock.restart();
    clock.parkAtEnd();
    expect(clock.position()).toBe(4000);
    expect(clock.state).toBe("ended");
  });
});

describe("the fetch shim", () => {
  it("answers GET /api from the recording at the replay clock, never from the network", async () => {
    const { replayFetch, passthrough, clock, advance } = setup();
    let res = await replayFetch("/api/demo/run", { cache: "no-store" });
    expect(await res.json()).toEqual(RUN_IDLE);
    clock.start();
    advance(1500);
    res = await replayFetch("/api/demo/run");
    expect(await res.json()).toEqual(RUN_ON);
    expect(passthrough).not.toHaveBeenCalled();
  });
  it("answers 404 in the API error format before a route has its first record", async () => {
    const { replayFetch } = setup();
    const res = await replayFetch("/api/payments?limit=20");
    expect(res.status).toBe(404);
    expect(((await res.json()) as { error: { code: string } }).error.code).toBe("not_found");
  });
  it("keeps the recorded status of a route that changes", async () => {
    const { replayFetch, clock, advance } = setup();
    clock.start();
    advance(3000);
    expect((await replayFetch("/api/payments/p1/explanation")).status).toBe(404);
    advance(4000);
    const res = await replayFetch("/api/payments/p1/explanation");
    expect(res.status).toBe(200);
    expect(((await res.json()) as { text: string }).text).toBe("Declined");
  });
  it("starts the clock on the POST that starts the story and answers with the recorded response", async () => {
    const { replayFetch, clock } = setup();
    expect(clock.state).toBe("idle");
    const res = await replayFetch("/api/demo/run", { method: "POST" });
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual(RUN_ON);
    expect(clock.state).toBe("playing");
  });
  it("ignores the analytics window the console builds from the clock", async () => {
    const { replayFetch } = setup();
    const res = await replayFetch("/api/analytics?from=2030-01-01T00:00:00.000Z&to=2030-01-02T00:00:00.000Z");
    expect(res.status).toBe(200);
  });
  it("refuses every other change with a read-only answer", async () => {
    const { replayFetch, passthrough } = setup();
    for (const url of [
      "/api/agent/runs/r1/actions/a1/approve",
      "/api/agent/runs/r1/actions/a1/reject",
      "/api/demo/outage",
    ]) {
      const res = await replayFetch(url, { method: "POST", body: "{}" });
      expect(res.status).toBe(405);
      expect(((await res.json()) as { error: { code: string } }).error.code).toBe("replay_read_only");
    }
    expect(passthrough).not.toHaveBeenCalled();
  });
  it("stopping the demo restarts the replay at its idle state", async () => {
    const { replayFetch, clock, advance } = setup();
    await replayFetch("/api/demo/run", { method: "POST" });
    advance(5000);
    const res = await replayFetch("/api/demo/run", { method: "DELETE" });
    expect(await res.json()).toEqual(RUN_IDLE);
    expect(clock.state).toBe("idle");
  });
  it("passes anything outside /api to the real fetch (the recording itself)", async () => {
    const { replayFetch, passthrough } = setup();
    await replayFetch("/replay/story.json");
    expect(passthrough).toHaveBeenCalledTimes(1);
  });
  it("accepts a URL object and an absolute same-origin address", async () => {
    const { replayFetch } = setup();
    expect((await replayFetch(new URL("http://example.test/api/demo/run"))).status).toBe(200);
  });
});

describe("segmentFileUrl", () => {
  it("maps the dotted segment request of the router to the nested file the static export writes", () => {
    expect(segmentFileUrl("/payments/abc/__next.payments.$d$id.__PAGE__.txt?_rsc=x")).toBe(
      "/payments/abc/__next.payments/$d$id/__PAGE__.txt?_rsc=x",
    );
    expect(segmentFileUrl("/incidents/__next.incidents.__PAGE__.txt")).toBe("/incidents/__next.incidents/__PAGE__.txt");
  });
  it("leaves every other address alone", () => {
    expect(segmentFileUrl("/payments/abc/__next._full.txt")).toBe("/payments/abc/__next._full.txt");
    expect(segmentFileUrl("/_next/static/chunks/a.js")).toBe("/_next/static/chunks/a.js");
    expect(segmentFileUrl("/replay/story.json")).toBe("/replay/story.json");
  });
  it("is used for the passthrough requests of the shim", async () => {
    const { replayFetch, passthrough } = setup();
    await replayFetch("/incidents/__next.incidents.__PAGE__.txt");
    expect(passthrough).toHaveBeenCalledWith("/incidents/__next.incidents/__PAGE__.txt", undefined);
  });
});
