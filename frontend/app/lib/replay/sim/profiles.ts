// The plain constants of Relay's simulator and router that the in-browser model reuses (REL-78). Each value names the
// file it was copied from; docs/guides/replay.md lists what the model simplifies.

export type Processor = "A" | "B";
export const PROCESSORS: readonly Processor[] = ["A", "B"];

export type Profile = { decline: number; timeout: number; captureFailure: number };

// simulator/processors/profiles.py DEFAULT_PROFILES (decline_rate, timeout_rate, capture_failure_rate). Latency
// (p50/p95) is not modelled: the model works in whole seconds.
export const PROFILES: Record<Processor, Profile> = {
  A: { decline: 0.1, timeout: 0.02, captureFailure: 0.01 },
  B: { decline: 0.08, timeout: 0.01, captureFailure: 0.01 },
};

// api/app/routing/config.py health_settings(): the rolling window, the minimum attempts and the error threshold
// (api/app/routing/health.py classify: avoided when errors / attempts is strictly above the threshold).
export const HEALTH = { windowSeconds: 60, minAttempts: 5, errorThreshold: 0.5 } as const;

// api/app/domain/lifecycle.py MAX_ATTEMPTS: attempt 1 plus the single retry.
export const MAX_ATTEMPTS = 2;

// The window the model plays, in seconds. The committed outage demo sends 300 payments in this window.
export const WINDOW_SECONDS = 300;

// The `decline_rate + timeout_rate` base of Processor A: the "everyday failure rate" control is this figure in percent.
export const BASE_FAILURE_PCT = 12;
