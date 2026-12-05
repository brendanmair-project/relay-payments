export const FORMAT = "relay-replay/1";

export type Sample = { t_ms: number; status: number; body: unknown };
export type ReplayDoc = {
  format: string;
  synthetic: boolean;
  seed: number;
  rate: number;
  path: "rules" | "model";
  recorded_at: string;
  duration_ms: number;
  approvals: { scripted: boolean; delay_ms: number };
  actions: Record<string, { status: number; body: unknown }>;
  series: Record<string, Sample[]>;
};

// Query parameters the console builds from the clock or from what it already holds. Same list as scripts/record_replay.py.
const VOLATILE = new Set(["from", "to", "after_seq"]);

/** A route's key: the path plus its query without the volatile parameters, the rest sorted by name. */
export function urlKey(url: string): string {
  const q = url.indexOf("?");
  const path = q < 0 ? url : url.slice(0, q);
  const pairs = q < 0 ? [] : [...new URLSearchParams(url.slice(q + 1)).entries()].filter(([k]) => !VOLATILE.has(k));
  pairs.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return pairs.length ? `${path}?${new URLSearchParams(pairs).toString()}` : path;
}

function latestAt(samples: Sample[], t: number): Sample | null {
  let found: Sample | null = null;
  for (const s of samples) {
    if (s.t_ms <= t) found = s;
    else break;
  }
  return found;
}

/**
 * The latest record of a route at or before `t`; null before its first record. A route with another query than any
 * recorded one falls back to the first recorded route with the same path (the nearest equivalent the console tolerates).
 */
export function lookup(doc: ReplayDoc, key: string, t: number): Sample | null {
  const exact = doc.series[key];
  if (exact) return latestAt(exact, t);
  const path = key.split("?")[0];
  const sibling = Object.keys(doc.series)
    .filter((k) => k.split("?")[0] === path)
    .sort()[0];
  return sibling ? latestAt(doc.series[sibling], t) : null;
}
