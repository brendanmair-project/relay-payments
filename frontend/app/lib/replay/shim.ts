import type { ReplayClock } from "./clock";
import { lookup, urlKey, type ReplayDoc } from "./format";

// Not a client component: it holds the one fetch of the recording file itself.
export type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const START = "POST /api/demo/run";

function json(status: number, body: unknown): Response {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  return new Response(text, { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

const error = (status: number, code: string, message: string) =>
  json(status, { error: { code, message, correlation_id: "replay" } });

function target(input: RequestInfo | URL): { path: string; method: string } | null {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  const method = typeof input === "object" && "method" in input ? input.method : "GET";
  const rest = raw.replace(/^[a-z][a-z0-9+.-]*:\/\/[^/]+/i, "");
  return rest.startsWith("/api/") || rest === "/api" ? { path: rest, method } : null;
}

/**
 * The router asks for a page's segment data as `/x/__next.a.b.__PAGE__.txt`; the static export writes it as
 * `/x/__next.a/b/__PAGE__.txt`. Without this a soft navigation falls back to a full page load, which would reset the
 * replay clock. Only that file name pattern is rewritten.
 */
export function segmentFileUrl(url: string): string {
  return url.replace(/\/(__next\.[^/?]*?)\.txt(?=$|\?)/, (whole, name: string) => {
    const parts = name.split(".");
    return parts.length > 2 ? `/${parts[0]}.${parts.slice(1).join("/")}.txt` : whole;
  });
}

function rewritten(input: RequestInfo | URL): RequestInfo | URL {
  if (typeof input === "string") return segmentFileUrl(input);
  if (input instanceof URL) {
    const next = segmentFileUrl(input.href);
    return next === input.href ? input : new URL(next);
  }
  const next = segmentFileUrl(input.url);
  return next === input.url ? input : new Request(next, input);
}

/**
 * The console's fetch in replay mode. GETs under /api answer the latest recorded body at or before the replay clock;
 * the POST that starts the story starts the clock; every other change is refused; nothing under /api reaches a network.
 */
export function createReplayFetch(opts: {
  load: () => Promise<ReplayDoc>;
  clock: ReplayClock;
  passthrough: FetchLike;
}): FetchLike {
  const { load, clock, passthrough } = opts;
  return async (input, init) => {
    const to = target(input);
    if (!to) return passthrough(rewritten(input), init);
    const method = (init?.method ?? to.method).toUpperCase();
    const doc = await load();
    const key = urlKey(to.path);
    if (method === "GET") {
      const sample = lookup(doc, key, clock.position());
      return sample ? json(sample.status, sample.body) : error(404, "not_found", "Not found");
    }
    if (key === "/api/demo/run" && method === "POST") {
      clock.start();
      const action = doc.actions[START];
      return action ? json(action.status, action.body) : error(409, "replay_unavailable", "No recorded start");
    }
    if (key === "/api/demo/run" && method === "DELETE") {
      clock.restart();
      const idle = lookup(doc, key, 0);
      return idle ? json(idle.status, idle.body) : error(404, "not_found", "Not found");
    }
    return error(405, "replay_read_only", "Recorded run: nothing can be changed in the replay.");
  };
}
