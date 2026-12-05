# The recorded replay: record, build, preview and host

The replay is the console with story mode, the operations dashboard and the AI operations agent's live steps, played back from one recorded run. It is a static site: no backend, no API key and no model run behind it, and it shows only synthetic data (ADR-0019, decision 7). Nothing here publishes anything; hosting needs the owner's yes.

## 1. Record a run

From the repository root, with Docker running:

```
python scripts/record_replay.py              # rules path: the model is unreachable, every answer is rules text
python scripts/record_replay.py --model      # model path: only if the host Ollama runs; the file records which path was used
```

The script (standard library only) runs `docker compose down -v`, `up -d --wait --build`, starts the story through the console's own endpoint (`POST /api/demo/run` on http://localhost:3000, the route the **Run the outage demo** button uses), and polls every GET route the console uses about once a second until the story has finished and the agent's run is final. It approves each pending agent action through the console's own approve route 5 seconds after it appears, so the "waiting for your approval" step is visible; the file says the approvals were scripted (`approvals.scripted`). It stops the stack at the end (`--keep` leaves it running). Run one stack at a time.

The result is `frontend/replay/story.json`:

- `format: "relay-replay/1"`, `synthetic: true`, `seed`, `rate`, `path` (`rules` or `model`), `recorded_at`, `duration_ms`, `approvals`.
- `actions`: the recorded response of the POST that starts the story.
- `series`: per route key (path plus query, without the clock-built `from`, `to` and the incremental `after_seq`), only the changes: `[{t_ms, status, body}]`. Payments, events, processor health, incidents, routing holds, analytics, explanations and the agent's runs with their steps all come from this.

Before writing, the script refuses a leak (key header, internal host name, e-mail address, phone-like number) and a file over 2 MiB, the per-file cap. The committed recording is the rules path, 130 seconds.

## 2. Build the static site

```
npm --prefix frontend ci
npm --prefix frontend run build:replay
```

`build:replay` copies the app without its server routes (`app/api`), tests and `proxy.ts` into `frontend/.replay-build`, runs `next build` there with `NEXT_PUBLIC_RELAY_REPLAY=1` (a static export, `output: "export"`), moves the export to **`frontend/replay-dist`**, adds the recording at `replay/story.json` and a generated `_headers` file, and then runs the leak scan over the output (`frontend/replay/scan.test.ts` with `REPLAY_BUILD_REQUIRED=1`, PR-27). The live console is not affected: without the flag nothing changes. Both folders are git-ignored.

In the build, a small fetch shim installed before the components run answers every `GET /api/...` with the latest recorded body at or before the replay clock; the **Run the outage demo** button starts the clock; approve, reject, lift and the other changes are disabled or refused ("Recorded run: approvals were made by a script"). A slim sticky bar with pause and play, restart and 2x speed shows only while the recorded story plays or is paused; the page's recorded-story section says it is a recorded synthetic replay. Pages opened directly (a payment or incident page) show the recording as it ended.

## 3. Preview and check locally

```
npm --prefix frontend run serve:replay       # http://127.0.0.1:4173, applies replay-dist/_headers like the host
npm --prefix frontend run e2e:replay         # Playwright: plays the run to the end (about 2.5 minutes), axe at 1280, 375 and 320 px
```

The checks also cover the simulated run (REL-78): the before/after figures, Generate with another seed and outage, a bad seed, a shared link, the data table, no request outside the static origin, and axe plus no sideways scroll at 1280, 375 and 320 px. They assert the captions in order (Processor A failing, Relay routing to Processor B, the agent investigating, waiting for approval, Money recovered), the protected-by-failover figure, no axe violations and no sideways scroll at 1280, 375 and 320 px, no request outside the static origin and none to `/api`, and no console error under the Content-Security-Policy. `REL75_SHOTS=<folder>` saves screenshots.

## 4. Cloudflare Pages settings (prepared, not published)

Create the Pages project from the repository only when the owner says yes. Settings:

| Setting | Value |
|---|---|
| Framework preset | None |
| Root directory | `frontend` |
| Build command | `npm ci && npm run build:replay` |
| Build output directory | `replay-dist` |
| Environment variable `NODE_VERSION` | `24` (the version used to build and test; 22 or later works) |

No other variable is needed: the build reads no secret, and nothing in the output holds one. `_headers` is generated into the output folder with one rule per page: a strict `Content-Security-Policy` (`default-src 'none'`; scripts only from the same origin plus the hash of each inline script of that page; styles from the same origin; `connect-src 'self'`; no framing; no third-party source), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `X-Frame-Options: DENY`. The one relaxation is `style-src-attr 'unsafe-inline'`, for the two bar widths of the value story. A `_headers` file allows 100 rules; the build fails if the recording needs more pages than that (the current one needs about 70).

## 5. The simulated run at the top (REL-78)

The page opens with a run simulated in the visitor's browser, above the recorded story. It shows "during a processor outage, static routing approved X% of payments, Relay approved Y%", the payments saved, a **Generate new run** panel, the success rate over time with and without Relay (the outage window hatched), where Relay sent the payments, and a plain-English timeline. It is labelled "Simulated in your browser: synthetic data" in the header and beside the controls and never claims to be the recorded run. It needs no network, backend, key or model: the build stays static and the strict `_headers` apply unchanged (bar widths are style attributes, the one relaxation already granted; the charts are inline SVG attributes).

- Code: `frontend/app/lib/replay/sim/` (pure TypeScript, no dependency: `prng.ts`, `profiles.ts`, `params.ts`, `model.ts`), `frontend/app/SimulatedRun.tsx` and `SimCharts.tsx`. The recorded story and console follow under "The recorded outage story". The sticky replay bar (pause, play, restart, 2x) shows only while the recorded story plays or is paused.
- Controls and ranges (`params.ts` `RANGES`): seed 0 to 4294967295; outage processor A or B; outage start 0 to 290 s of a 300 s window; outage length 10 to 200 s; severity 30 to 100% (the share of calls to the processor that fail; 100% is a full outage); payment volume 100 to 2,000; everyday failure rate 4 to 30% (Processor A's decline plus time-out rate, 12% by default; both processors' declines and time-outs scale with it).
- Share link: the seed and parameters go into the URL hash after Run (`#seed=7&out=A&start=100&len=100&sev=100&vol=300&fail=12`). A hash is read when the page loads or the hash changes; an invalid or hostile field falls back to its default.
- Determinism: one Mulberry32 stream per seed; every payment's draws are made up front in a fixed order, so static routing and Relay see the same payments and the same luck, and the same seed always gives the same result (a test runs a seed twice).

### What the model reuses (from the real code)

| Constant | Source |
|---|---|
| Processor A: decline 0.10, time-out 0.02, capture failure 0.01; B: 0.08, 0.01, 0.01 | `simulator/processors/profiles.py:30-36` |
| Authorize then capture; time-out first, then decline; capture fails with `capture_failed` | `simulator/processors/outcomes.py:36-63` |
| A processor in an outage answers nothing | `simulator/processors/simulator.py:37-39` |
| Health window 60 s, at least 5 attempts, avoided when errors / attempts is strictly above 0.5 | `api/app/routing/config.py:37-39`, `api/app/routing/health.py` `classify` |
| Errors are time-out, outage and capture failure; declines are not errors | `api/app/routing/health.py` `ERROR_REASONS` |
| Rules: prefer A, use B only when A is avoided and B is not; static: always A | `api/app/routing/router.py:24-38` |
| One retry on the other processor; static never retries | `api/app/routing/router.py:44` `decide_retry`, `api/app/routing/config.py:12-13` |
| At most 2 attempts; a failure after authorize (capture) is final; a decline is final | `api/app/domain/lifecycle.py:12` (`MAX_ATTEMPTS`), `:108-114` |
| Only a payment that failed (not declined) with an attempt left is retried | `api/app/worker/handlers.py:181-186` |

So in the model a **decline is final**, a **capture failure is final**, and a **time-out or outage at authorize is retried once on the other processor**.

### What the model simplifies

- Time is whole seconds in a fixed 300 s window; latency (p50, p95), the processor timeout (5 s), the sweeper and re-drive are not modelled. A retry happens 0.5 s after the first attempt.
- The health window is a list of attempts kept in memory (the router reads the events table). An attempt and its error count at the same instant.
- Draws come from one seeded stream, not the simulator's SHA-256 draws per payment reference, so a seed does not reproduce the recorded run's payments, only its statistics.
- One merchant, one currency (USD shown), order values drawn from a simple skewed distribution (about $5 to $300); the money figure is labelled estimated.
- Not modelled: the adaptive and hybrid strategies, routing holds, idempotency and late results, the AI explanations and the agent.
- The re-test flapping is real router behaviour and is shown, not hidden: while a processor is avoided, its old failures age out of the 60 s window, it drops below five attempts (`unknown`), the rules send a payment to it again, that fails, and traffic goes back. The timeline reports it ("re-tested Processor A 2 times"). No cooldown was invented.
- With severity under 100% the processor fails only some calls, so it may never cross the 50% line; the timeline then says Relay kept routing as normal and retries did the rescuing.

### Tolerance against the recorded run

The recorded outage demo's paired figures are in `replay/story.json` (`/api/analytics/baseline`: seed 7, 300 payments, Processor A down for payments 100 to 199, static 58%, Relay 89%). With the default parameters (the same shape: 300 payments, outage 100 s to 200 s) the model's seed 7 gives 55.7% static and 90.0% with Relay, and the mean over seeds 1 to 50 is 56.7% and 88.1%. `sim.test.ts` requires seed 7 and the mean over seeds 1 to 50 each to be within 3 points of the recorded static rate and 4 points of the recorded Relay rate. No constant was tuned to reach this; the model uses the real defaults. The recorded run is one sample of 300 payments (a standard error of about 3 points), so the model is compared with it by tolerance, not equality.

## Notes

- The Next.js build can stop once with a security-advisory notice for the installed version and continue when the same command is run again; the build script keeps the staged `.next` folder so that retry works. Upgrading is a separate dependency decision for the owner.
- The scan exempts one string: the URL polyfill Next.js ships (`"localhost"===x.host`). The recording and the pages are scanned without exemption.
- To refresh the replay: record again, run `build:replay`, run `e2e:replay`, commit `frontend/replay/story.json`.
