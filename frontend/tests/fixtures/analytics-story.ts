// A real `GET /analytics` response, captured from the running docker compose stack after one seeded outage story run
// (seed 66, 90 synthetic payments, Processor A down for the middle of the run, model unreachable so explanations are
// rules text; REL-73). Not edited by hand. Synthetic ids and times only.
import type { AnalyticsData } from "../../app/lib/types";

export const storyAnalytics: AnalyticsData = {
  window: {
    from: "2026-11-15T15:34:45.121Z",
    to: "2026-11-16T15:34:45.121Z",
    processor: null,
  },
  volume: {
    payments: 90,
    final: 90,
  },
  latency: {
    count: 90,
    p50_ms: 4968.297,
    p95_ms: 15185.612,
    p99_ms: 21603.593,
  },
  processors: {
    A: {
      volume: 74,
      captured: 42,
      failed: 0,
      declined: 6,
      success_rate: 0.875,
      latency: {
        count: 48,
        p50_ms: 1972.071,
        p95_ms: 7285.729,
        p99_ms: 7357.536,
      },
      call_latency: {
        count: 116,
        p50_ms: 86.0,
        p95_ms: 408.0,
        p99_ms: 5006.0,
      },
      failure_reasons: {
        card_expired: 3,
        do_not_honor: 1,
        insufficient_funds: 2,
        outage: 24,
        timeout: 2,
      },
    },
    B: {
      volume: 42,
      captured: 39,
      failed: 1,
      declined: 2,
      success_rate: 0.9286,
      latency: {
        count: 42,
        p50_ms: 7867.912,
        p95_ms: 20231.328,
        p99_ms: 21603.593,
      },
      call_latency: {
        count: 82,
        p50_ms: 230.0,
        p95_ms: 767.0,
        p99_ms: 5006.0,
      },
      failure_reasons: {
        card_expired: 1,
        insufficient_funds: 1,
        timeout: 1,
      },
    },
  },
  revenue_recovered_by_rescue_path: {
    retry: {
      count: 24,
      amount_minor_by_currency: {
        EUR: 546999,
        GBP: 376493,
        JPY: 441385,
        USD: 1965217,
      },
    },
    failover: {
      count: 15,
      amount_minor_by_currency: {
        GBP: 457800,
        USD: 1437547,
      },
    },
    redrive: {
      count: 0,
      amount_minor_by_currency: {},
    },
  },
  money_saved: {
    payments_rescued: {
      count: 24,
      by_rescue_path: {
        failover: {
          count: 0,
          amount_minor_by_currency: {},
        },
        retry: {
          count: 24,
          amount_minor_by_currency: {
            EUR: 546999,
            GBP: 376493,
            JPY: 441385,
            USD: 1965217,
          },
        },
      },
    },
    protected_by_failover: {
      count: 15,
      amount_minor_by_currency: {
        GBP: 457800,
        USD: 1437547,
      },
      estimated: true,
      label: "estimated: without failover these payments would have gone to the failing processor",
      definition:
        "Payments protected by failover: a payment whose first attempt was routed straight to a healthy processor while the other was avoided (routed reason failover) or held (reason held), and that was captured. The count and the captured amount in minor units per currency, never summed across currencies. It is an estimate: it assumes each of these payments would have failed on the avoided processor. A payment that failed an attempt and was captured on a later one is rescued, not protected, so the two figures never count the same payment.",
    },
    revenue_recovered: {
      amount_minor_by_currency: {
        EUR: 546999,
        GBP: 376493,
        JPY: 441385,
        USD: 1965217,
      },
      definition:
        "Revenue recovered counts only payments that failed an attempt on one processor and were captured on a later attempt, by how the capturing attempt was routed (failover or retry), as integer minor units per currency, never summed across currencies. A payment captured on its first attempt, or one that failed on every attempt, is not counted.",
    },
    investigation_time_saved: {
      estimated: true,
      label: "estimated against the 2-hour manual baseline",
      baseline_seconds: 7200,
      explained_failures: 9,
      seconds_saved: 64797.103,
      definition:
        "For each final failure that has a stored explanation: the 2-hour manual baseline of ADR-0009 (an assumption, not a measurement) minus the measured time from the payment's final failure to its stored explanation, never below zero, summed over the window. The total is an estimate against that baseline, not measured time saved.",
    },
  },
  time_to_explanation: {
    available: true,
    sources: {
      rules: {
        count: 9,
        p50_ms: 342.626,
        p95_ms: 521.262,
      },
    },
    all: {
      count: 9,
      p50_ms: 342.626,
      p95_ms: 521.262,
    },
    fallback_rate: 1.0,
    fallback_reasons: {
      model_unreachable: 9,
    },
    fallback_cause_mismatch: 0,
    fallback_model_failures: 9,
    backlog_max: 2,
    backlog_end: 0,
  },
};
