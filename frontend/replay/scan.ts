// REL-75 (PR-27): what the recording and the static build must never hold. The same patterns guard the exporter
// (`LEAKS` in scripts/record_replay.py). Built from parts where a file would otherwise match its own check.
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

export type Finding = { file: string; label: string; match: string };

const HOSTS = ["api", "simulator", "postgres", "valkey", "ollama"].map((h) => `${h}:`).join("|");
const PATTERNS: [string, RegExp][] = [
  ["API key header", /x-api-key/i],
  ["internal host name", new RegExp(`\\b(?:${HOSTS})|localhost|127\\.0\\.0\\.1|host\\.docker\\.internal`, "i")],
  ["internal host name", /\b(?:postgres|valkey|ollama|simulator)\b/i],
  ["e-mail address", /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/],
  ["phone-like number", /(?<![\w-])\+?\d{1,3}[ .-]?\(?\d{2,4}\)?[ .-]\d{3,4}[ .-]\d{3,4}(?![\w-])/],
];

export function scanText(text: string): { label: string; match: string }[] {
  const found: { label: string; match: string }[] = [];
  for (const [label, pattern] of PATTERNS) {
    const m = pattern.exec(text);
    if (m) found.push({ label, match: m[0] });
  }
  return found;
}

// One known false positive: the URL polyfill Next.js ships for old browsers (core-js) compares a parsed file URL's host
// with "localhost". It is framework code, not one of our host names; nothing else is exempt, and the recording and the
// pages are scanned without any exemption.
const FRAMEWORK_URL_POLYFILL = /"localhost"===\w+\.host/g;

const TEXT = /\.(html|js|css|json|txt|map|svg|xml|webmanifest)$|(^|[\\/])_headers$/;

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

/** Every text file under `dir`, scanned; `secrets` are literal values (the API key) that must not appear at all. */
export function scanDir(dir: string, secrets: string[] = []): Finding[] {
  const findings: Finding[] = [];
  for (const path of walk(dir).filter((p) => TEXT.test(p))) {
    const raw = readFileSync(path, "utf8");
    const text = path.endsWith(".js") ? raw.replace(FRAMEWORK_URL_POLYFILL, "") : raw;
    const file = relative(dir, path);
    for (const f of scanText(text)) findings.push({ file, ...f });
    for (const s of secrets) if (text.includes(s)) findings.push({ file, label: "API key value", match: "(redacted)" });
  }
  return findings;
}
