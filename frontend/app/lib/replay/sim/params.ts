import { type Processor } from "./profiles";

export type SimParams = {
  seed: number;
  outageProcessor: Processor;
  outageStartS: number;
  outageLengthS: number;
  severityPct: number;
  volume: number;
  failureRatePct: number;
};

export type Range = { min: number; max: number; step: number };

// The documented ranges of the controls (docs/guides/replay.md).
export const RANGES = {
  seed: { min: 0, max: 4294967295, step: 1 },
  outageStartS: { min: 0, max: 290, step: 5 },
  outageLengthS: { min: 10, max: 200, step: 5 },
  severityPct: { min: 30, max: 100, step: 5 },
  volume: { min: 100, max: 2000, step: 50 },
  failureRatePct: { min: 4, max: 30, step: 1 },
} as const satisfies Record<string, Range>;

// The committed outage demo: seed 7, 300 payments, Processor A down for payments 100 to 199 (a full outage).
export const DEFAULT_PARAMS: SimParams = {
  seed: 7,
  outageProcessor: "A",
  outageStartS: 100,
  outageLengthS: 100,
  severityPct: 100,
  volume: 300,
  failureRatePct: 12,
};

type NumericKey = keyof typeof RANGES;
const FIELDS: { field: NumericKey; label: string; hash: string }[] = [
  { field: "seed", label: "Seed", hash: "seed" },
  { field: "outageStartS", label: "Outage start", hash: "start" },
  { field: "outageLengthS", label: "Outage length", hash: "len" },
  { field: "severityPct", label: "Severity", hash: "sev" },
  { field: "volume", label: "Payment volume", hash: "vol" },
  { field: "failureRatePct", label: "Everyday failure rate", hash: "fail" },
];

function toNumber(value: unknown): number {
  if (typeof value === "number") return value;
  if (typeof value === "string" && /^\d+$/.test(value.trim())) return Number(value.trim());
  return Number.NaN;
}

/** Checks every field against its documented range; an invalid field keeps its default and adds one error. */
export function validateParams(input: Record<string, unknown>): { params: SimParams; errors: string[] } {
  const params: SimParams = { ...DEFAULT_PARAMS };
  const errors: string[] = [];
  for (const f of FIELDS) {
    const { min, max } = RANGES[f.field];
    const n = toNumber(input[f.field]);
    if (Number.isInteger(n) && n >= min && n <= max) params[f.field] = n;
    else errors.push(`${f.label} must be a whole number from ${min} to ${max}.`);
  }
  const processor = input.outageProcessor;
  if (processor === "A" || processor === "B") params.outageProcessor = processor;
  else errors.push("The processor that goes down must be A or B.");
  return { params, errors };
}

/** The share link: `#seed=7&out=A&start=100&len=100&sev=100&vol=300&fail=12`. */
export function paramsToHash(p: SimParams): string {
  const parts = [`seed=${p.seed}`, `out=${p.outageProcessor}`];
  for (const f of FIELDS.slice(1)) parts.push(`${f.hash}=${p[f.field]}`);
  return `#${parts.join("&")}`;
}

/** Reads a share link; every missing or invalid field keeps its default, so a hostile hash can only pick valid numbers. */
export function paramsFromHash(hash: string): SimParams {
  const query = new URLSearchParams(hash.replace(/^#/, ""));
  const params: SimParams = { ...DEFAULT_PARAMS };
  for (const f of FIELDS) {
    const raw = query.get(f.hash);
    if (raw === null) continue;
    const one = validateParams({ ...DEFAULT_PARAMS, [f.field]: raw });
    if (one.errors.length === 0) params[f.field] = one.params[f.field];
  }
  const out = query.get("out");
  if (out === "A" || out === "B") params.outageProcessor = out;
  return params;
}
