// A tiny static server for the built replay (REL-75): `npm run serve:replay` (port 4173, or PORT). It serves
// replay-dist the way Cloudflare Pages does (clean URLs for .html files) and applies the generated `_headers` file,
// so the local checks run under the same Content-Security-Policy as the hosted page. It makes no outside request.
import { createServer } from "node:http";
import { existsSync, readFileSync, statSync } from "node:fs";
import { dirname, extname, join, normalize, resolve, sep } from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const dist = resolve(process.argv[2] ?? join(root, "replay-dist"));
const port = Number(process.env.PORT ?? 4173);

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
};

/** `_headers`: a path line, then indented "Name: value" lines. */
export function parseHeaders(text) {
  const rules = new Map();
  let current = null;
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim() || line.startsWith("#")) continue;
    if (/^\s/.test(line)) {
      const i = line.indexOf(":");
      if (current && i > 0) rules.get(current).push([line.slice(0, i).trim(), line.slice(i + 1).trim()]);
    } else {
      current = line.trim();
      rules.set(current, []);
    }
  }
  return rules;
}

const rules = existsSync(join(dist, "_headers"))
  ? parseHeaders(readFileSync(join(dist, "_headers"), "utf8"))
  : new Map();

function resolveFile(pathname) {
  const clean = normalize(decodeURIComponent(pathname)).replace(/^([/\\])+/, "");
  const base = resolve(dist, clean);
  if (base !== dist && !base.startsWith(dist + sep)) return null;
  for (const candidate of [base, `${base}.html`, join(base, "index.html")]) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate;
  }
  return null;
}

createServer((req, res) => {
  const pathname = new URL(req.url ?? "/", "http://static.local").pathname;
  const file = resolveFile(pathname);
  if (!file) {
    res.writeHead(404, { "content-type": "text/plain" }).end("Not found");
    return;
  }
  const headers = { "content-type": TYPES[extname(file)] ?? "application/octet-stream" };
  for (const [name, value] of rules.get(pathname.length > 1 ? pathname.replace(/\/$/, "") : pathname) ?? [])
    headers[name] = value;
  res.writeHead(200, headers).end(readFileSync(file));
}).listen(port, "127.0.0.1", () => console.log(`replay on http://127.0.0.1:${port}`));
