// The in-browser model of an outage (REL-78): the same synthetic payments go through static routing (every payment to
// Processor A, no retry) and through Relay's rules (failover on health, one retry on the other processor).
//
// It is a documented simplification of the simulator (simulator/processors) and the router (api/app/routing); the
// simplifications are listed in docs/guides/replay.md. Pure TypeScript, no I/O, and a function of its parameters only.
import { type SimParams } from "./params";
import { mulberry32 } from "./prng";
import {
  BASE_FAILURE_PCT,
  HEALTH,
  MAX_ATTEMPTS,
  PROFILES,
  WINDOW_SECONDS,
  type Processor,
  type Profile,
} from "./profiles";

export const SLICE_SECONDS = 15;

export type Bucket = {
  startS: number;
  payments: number;
  staticApproved: number;
  relayApproved: number;
  relayToA: number;
  relayToB: number;
};

export type SimEvent = {
  atS: number;
  kind: "outage-start" | "failover" | "retest" | "outage-end" | "return" | "retries" | "note";
  text: string;
};

export type SimResult = {
  params: SimParams;
  total: number;
  staticApproved: number;
  relayApproved: number;
  staticRate: number;
  relayRate: number;
  /** Relay approvals minus static approvals, in payments. */
  saved: number;
  /** The same difference in the payments' value, in minor units (USD, an assumed order value). */
  savedValueMinor: number;
  retried: number;
  retriedApproved: number;
  failoverRouted: number;
  buckets: Bucket[];
  events: SimEvent[];
};

type Draws = { auth: number; severity: number; capture: number };
type Payment = { atS: number; amountMinor: number; draws: Record<Processor, Draws> };
type Attempt = { approved: boolean; error: boolean; retryable: boolean };

const other = (p: Processor): Processor => (p === "A" ? "B" : "A");
const percent = (x: number) => Math.round(x * 100);

function scaledProfile(p: Processor, scale: number): Profile {
  const base = PROFILES[p];
  return { decline: base.decline * scale, timeout: base.timeout * scale, captureFailure: base.captureFailure };
}

export function simulate(params: SimParams): SimResult {
  const rnd = mulberry32(params.seed);
  const total = params.volume;
  const scale = params.failureRatePct / BASE_FAILURE_PCT;
  const profiles: Record<Processor, Profile> = { A: scaledProfile("A", scale), B: scaledProfile("B", scale) };
  const severity = params.severityPct / 100;
  const outageEnd = Math.min(WINDOW_SECONDS, params.outageStartS + params.outageLengthS);
  const down = params.outageProcessor;

  // Every payment's draws are made up front in a fixed order, so both routings see the same payments and the same luck.
  const payments: Payment[] = [];
  for (let i = 0; i < total; i++) {
    const atS = ((i + rnd()) / total) * WINDOW_SECONDS;
    const amountMinor = 500 + Math.floor(rnd() * rnd() * 29500);
    const draw = (): Draws => ({ auth: rnd(), severity: rnd(), capture: rnd() });
    payments.push({ atS, amountMinor, draws: { A: draw(), B: draw() } });
  }

  // One call to a processor: authorize, then capture (simulator/processors/outcomes.py decide). A timeout or an outage
  // at authorize is retryable; a decline is final; a failure at capture is final (lifecycle.py: failed from authorized).
  const attempt = (p: Processor, pay: Payment, atS: number): Attempt => {
    const d = pay.draws[p];
    const prof = profiles[p];
    if (p === down && atS >= params.outageStartS && atS < outageEnd && d.severity < severity)
      return { approved: false, error: true, retryable: true };
    if (d.auth < prof.timeout) return { approved: false, error: true, retryable: true };
    if (d.auth < prof.timeout + prof.decline) return { approved: false, error: false, retryable: false };
    if (d.capture < prof.timeout + prof.captureFailure) return { approved: false, error: true, retryable: false };
    return { approved: true, error: false, retryable: false };
  };

  const bucketCount = Math.ceil(WINDOW_SECONDS / SLICE_SECONDS);
  const buckets: Bucket[] = Array.from({ length: bucketCount }, (_, i) => ({
    startS: i * SLICE_SECONDS,
    payments: 0,
    staticApproved: 0,
    relayApproved: 0,
    relayToA: 0,
    relayToB: 0,
  }));

  const events: SimEvent[] = [];
  const log: { t: number; p: Processor; error: boolean }[] = [];
  let staticApproved = 0;
  let relayApproved = 0;
  let staticValue = 0;
  let relayValue = 0;
  let retried = 0;
  let retriedApproved = 0;
  let failoverRouted = 0;
  let inFailover = false;
  let failedOver = false;
  let returned = false;
  let retests = 0;
  let worstRate = 0;

  for (const pay of payments) {
    const bucket = buckets[Math.min(bucketCount - 1, Math.floor(pay.atS / SLICE_SECONDS))];
    bucket.payments++;

    // Static routing: always A, no retry.
    if (attempt("A", pay, pay.atS).approved) {
      staticApproved++;
      staticValue += pay.amountMinor;
      bucket.staticApproved++;
    }

    // Relay: health over the last window (api/app/routing/health.py), then the rules (router.py decide_rules).
    while (log.length > 0 && log[0].t < pay.atS - HEALTH.windowSeconds) log.shift();
    const counts = { A: { attempts: 0, errors: 0 }, B: { attempts: 0, errors: 0 } };
    for (const e of log) {
      if (e.t > pay.atS) continue;
      counts[e.p].attempts++;
      if (e.error) counts[e.p].errors++;
    }
    const avoided = (p: Processor) =>
      counts[p].attempts >= HEALTH.minAttempts && counts[p].errors / counts[p].attempts > HEALTH.errorThreshold;
    if (pay.atS >= params.outageStartS && counts[down].attempts >= HEALTH.minAttempts)
      worstRate = Math.max(worstRate, counts[down].errors / counts[down].attempts);

    const failover = avoided("A") && !avoided("B");
    const first: Processor = failover ? "B" : "A";
    if (failover) {
      failoverRouted++;
      if (!inFailover) {
        inFailover = true;
        if (!failedOver) {
          failedOver = true;
          events.push({
            atS: pay.atS,
            kind: "failover",
            text: `Relay saw ${counts.A.errors} of ${counts.A.attempts} recent Processor A attempts fail (over half) and began sending new payments to Processor B.`,
          });
        }
      }
    } else if (inFailover) {
      inFailover = false;
      if (pay.atS < outageEnd) retests++;
      else if (!returned) {
        returned = true;
        events.push({
          atS: pay.atS,
          kind: "return",
          text: `Processor ${down}'s recent failures aged out of the ${HEALTH.windowSeconds}-second window, so Relay started sending it payments again.`,
        });
      }
    }

    let approved = false;
    let route = first;
    let when = pay.atS;
    for (let n = 1; n <= MAX_ATTEMPTS; n++) {
      const result = attempt(route, pay, when);
      log.push({ t: when, p: route, error: result.error });
      if (n === 1) {
        if (route === "A") bucket.relayToA++;
        else bucket.relayToB++;
      }
      if (n === 2 && result.approved) retriedApproved++;
      if (result.approved) {
        approved = true;
        break;
      }
      if (!result.retryable || n === MAX_ATTEMPTS) break;
      retried++;
      route = other(route); // router.py decide_retry: the retry goes to the other processor
      when += 0.5;
    }
    if (approved) {
      relayApproved++;
      relayValue += pay.amountMinor;
      bucket.relayApproved++;
    }
  }

  const outageStartText =
    params.severityPct < 100
      ? `Processor ${down} began failing ${params.severityPct}% of its calls.`
      : `Processor ${down} went down.`;
  events.push({ atS: params.outageStartS, kind: "outage-start", text: outageStartText });
  events.push({
    atS: outageEnd,
    kind: "outage-end",
    text:
      params.outageStartS + params.outageLengthS > WINDOW_SECONDS
        ? `The ${WINDOW_SECONDS}-second window ended while Processor ${down} was still down.`
        : `Processor ${down} recovered.`,
  });
  if (retests > 0)
    events.push({
      atS: params.outageStartS + params.outageLengthS / 2,
      kind: "retest",
      text: `During the outage Relay re-tested Processor ${down} ${retests} time${retests === 1 ? "" : "s"} when its old failures aged out of the ${HEALTH.windowSeconds}-second window; each test failed again and traffic went back to the other processor.`,
    });
  if (!failedOver)
    events.push({
      atS: params.outageStartS,
      kind: "note",
      text:
        down === "B"
          ? "Processor B is the backup, so Relay kept sending new payments to Processor A; only retries reached B."
          : `Processor ${down} never failed more than half of its recent attempts (at worst ${percent(worstRate)}%), so Relay kept routing as normal and retries did the rescuing.`,
    });
  if (inFailover && !returned)
    events.push({
      atS: WINDOW_SECONDS,
      kind: "note",
      text: `The window ended while Relay was still sending new payments around Processor ${down}.`,
    });
  if (retried > 0)
    events.push({
      atS: WINDOW_SECONDS,
      kind: "retries",
      text: `${retriedApproved} of ${retried} payments that failed on the first try were retried on the other processor and approved.`,
    });
  events.sort((a, b) => a.atS - b.atS);

  return {
    params,
    total,
    staticApproved,
    relayApproved,
    staticRate: staticApproved / total,
    relayRate: relayApproved / total,
    saved: relayApproved - staticApproved,
    savedValueMinor: relayValue - staticValue,
    retried,
    retriedApproved,
    failoverRouted,
    buckets,
    events,
  };
}
