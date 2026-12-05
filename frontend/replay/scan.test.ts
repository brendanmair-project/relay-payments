// @vitest-environment node
// REL-75 (PR-27): the recording and the static build hold no key, no internal host name and no personal data, and
// every figure keeps its synthetic label. The build part runs when the build output exists (`npm run build:replay`
// runs this file with REPLAY_BUILD_REQUIRED=1, which makes a missing build a failure).
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { scanDir, scanText } from "./scan";

const here = __dirname;
const recording = join(here, "story.json");
const dist = join(here, "..", "replay-dist");
const labels = (text: string) => scanText(text).map((f) => f.label);

describe("scanText", () => {
  it.each([
    ["API key header", "fetch(u,{headers:{'x-api-key':'abc'}})"],
    ["internal host name", "http://api:8000/payments"],
    ["internal host name", "http://simulator:8101"],
    ["internal host name", "postgres://relay@postgres/relay"],
    ["internal host name", "redis://valkey:6379"],
    ["internal host name", "http://ollama:11434"],
    ["internal host name", "http://localhost:3000"],
    ["internal host name", "http://127.0.0.1:8000"],
    ["internal host name", "host.docker.internal"],
    ["e-mail address", "contact someone@example.com now"],
    ["phone-like number", "call +1 415 555 0100"],
    ["phone-like number", "call (415) 555-0100"],
  ])("finds %s in %s", (label, text) => {
    expect(labels(text)).toContain(label);
  });

  it("does not flag ids, timestamps or amounts", () => {
    const text =
      '{"id":"12345678-1234-1234-1234-123456789012","at":"2026-11-17T10:00:00.123Z","amount_minor":1234567890,"n":"12.50 USD"}';
    expect(scanText(text)).toEqual([]);
  });
});

describe("scanDir", () => {
  it("reports file, label and match, and finds a given secret value", () => {
    const dir = mkdtempSync(join(tmpdir(), "relay-scan-"));
    mkdirSync(join(dir, "a"));
    writeFileSync(join(dir, "a", "x.js"), "const k='sekret-value-123';");
    writeFileSync(join(dir, "y.html"), "<p>http://localhost:3000</p>");
    writeFileSync(join(dir, "z.txt"), "all clear");
    const found = scanDir(dir, ["sekret-value-123"]);
    expect(found.map((f) => [f.file, f.label])).toEqual(
      expect.arrayContaining([
        [join("a", "x.js"), "API key value"],
        ["y.html", "internal host name"],
      ]),
    );
    expect(found.some((f) => f.file === "z.txt")).toBe(false);
  });
});

it("exempts only the framework's URL polyfill comparison, and only in scripts", () => {
  const dir = mkdtempSync(join(tmpdir(), "relay-scan-"));
  writeFileSync(join(dir, "a.js"), 'if("localhost"===s.host&&(s.host=""))');
  writeFileSync(join(dir, "b.js"), 'fetch("http://localhost:3000")');
  writeFileSync(join(dir, "c.html"), 'x"localhost"===s.host');
  expect(scanDir(dir).map((f) => f.file)).toEqual(["b.js", "c.html"]);
});

describe("the recording", () => {
  it("exists, is versioned, synthetic and clean", () => {
    expect(existsSync(recording)).toBe(true);
    const text = readFileSync(recording, "utf8");
    const doc = JSON.parse(text) as { format: string; synthetic: boolean; approvals: { scripted: boolean } };
    expect(doc.format).toBe("relay-replay/1");
    expect(doc.synthetic).toBe(true);
    expect(doc.approvals.scripted).toBe(true);
    expect(scanText(text)).toEqual([]);
    expect(Buffer.byteLength(text)).toBeLessThan(2 * 1024 * 1024);
  });
});

const required = process.env.REPLAY_BUILD_REQUIRED === "1";
describe.skipIf(!required && !existsSync(dist))("the static build output", () => {
  it("exists", () => {
    expect(existsSync(dist)).toBe(true);
  });

  it("holds no key, internal host name, e-mail address or phone-like number", () => {
    const secrets = [process.env.RELAY_API_KEY ?? ""].filter((s) => s.length >= 8);
    expect(scanDir(dist, secrets)).toEqual([]);
  });

  it("has no server route and no proxy output", () => {
    const names = readdirSync(dist);
    expect(names).not.toContain("api");
    expect(existsSync(join(dist, "api"))).toBe(false);
  });

  it("keeps the synthetic label and says it is a recorded replay", () => {
    const home = readFileSync(join(dist, "index.html"), "utf8");
    expect(home).toContain("Synthetic data only");
    expect(home).toContain("Recorded replay");
    expect(existsSync(join(dist, "replay", "story.json"))).toBe(true);
  });

  it("ships a headers file with a strict policy and no third-party script source", () => {
    const headers = readFileSync(join(dist, "_headers"), "utf8");
    expect(headers).toContain("Content-Security-Policy:");
    expect(headers).not.toMatch(/https?:\/\//);
    expect(headers).not.toContain("script-src 'self' 'unsafe-inline'");
    expect(headers).toContain("default-src 'none'");
  });
});
