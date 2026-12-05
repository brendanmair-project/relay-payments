# Phase 6 exit review (REL-76)

Date: 2026-11-18. Reviewed branch: REL-76 worktree `rel76`, based on `main` after REL-75 (PR #498, `60a26ef`) (REL-68 to REL-74 and REL-77 merged as #485 to #491 and #497). All data is synthetic. At the time of writing nothing was published; the replay has since been hosted (section 6).

Verdict key: Met, Partly met, Not met. Evidence is a command and what it printed, a file link, or a CI run.

## Summary

All four Phase 6 exit criteria are **Met**, with one limit the reader should know: the model's own severity and cause answers are often wrong, and the agent stays correct because the rules answer replaces them (criterion 3).

- Every incident in the seeded scenarios got a completed run, with the model reachable and with it unreachable (20 recorded runs).
- No action runs without approval; the allowlist is exactly four actions; an approved action runs once (named tests, section 1).
- The evaluation reports cause, severity and action accuracy per path with the fallback rate, against the rules-only baseline, and states a tolerance (`docs/evaluation/agent-evaluation.md`).
- The static replay plays the recorded story with no backend, contains no key, and passes axe with 0 violations at 1280, 375 and 320 px (7 of 7 Playwright checks, run 2026-11-18).

## 1. Roadmap exit criteria (`docs/product/roadmap.md`, Phase 6)

| Criterion | Verdict | Evidence |
|---|---|---|
| Every incident in the seeded outage story gets a completed run whose steps show the evidence, the answer's source (model or rules) and a confidence, with the model reachable and with it down | **Met** | Agent evaluation, "Each recorded run": the outage-story rows (model 1 to 3, rules 1) each show 1 incident, 1 resolved, agent run `completed`. "Steps" scores 1.00 in every scenario and on both stacks (each evaluation has detect, gather, classify and recommend in order, each with a rationale and a source). With the model down: `api/tests/agent/test_runner.py::test_with_the_model_down_the_run_completes_on_rules`, and the rules-only baseline runs (`OLLAMA_URL` pointing at a closed port) |
| No action runs without approval, an action outside the allowlist is refused, and an approved action runs exactly once, shown by tests | **Met** | `api/tests/agent/test_actions.py`: `test_the_allowlist_is_exactly_the_four_decided_actions`, `test_a_kind_outside_the_allowlist_cannot_be_stored`, `test_a_forged_kind_is_refused_and_never_runs`, `test_a_second_approval_is_409_and_repeats_no_effect`, `test_two_concurrent_approvals_execute_exactly_once`, `test_an_approved_action_cannot_be_rejected_afterwards`, `test_every_new_endpoint_requires_the_key`; the evaluation's action check holds that every proposed action is on the allowlist (Actions 1.00 in every scenario with an incident). These run in the CI `api` job on #498 |
| The evaluation reports cause, severity and action accuracy per path, with the fallback rate, against the rules-only baseline and a stated tolerance | **Met** | `docs/evaluation/agent-evaluation.md`: "Results per scenario", "Results per path", "Fallback rate", "Reproducibility and tolerance" (stated tolerance: at most 0.00 on detection, cause, severity, actions and steps, and 0.07 on the fallback rate, over three seeded repeats) |
| The replay plays the recorded run without a backend, contains no key, and passes axe with 0 violations at 1280, 375 and 320 px | **Met** | `npm --prefix frontend run build:replay` (build scan: 21 tests passed); `npm --prefix frontend run e2e:replay`: 7 passed in 2.8 minutes (idle at the three widths; the full story with captions in order; a payment page and an incident page; mid-story at 375 and 320 px), with no request to `/api` or off the static origin and no CSP error |

## 2. What the evaluation shows, including the weak points

Numbers are from `docs/evaluation/agent-evaluation.md` (20 recorded runs, seed 74, model `granite3.3:2b`, 3 repeats per scenario plus one rules-only run).

- **Scores.** Detection, severity, actions and steps are 1.00 in every scenario on both stacks. Cause is 1.00 in `outage-story` and `timeout-storm` and 0.50 in `both-outage` on both stacks: for processor A the agent says `mixed` where the injected fault is an outage (the rules do the same, so this is a rules limit, not a model limit).
- **The model alone is weak.** Its raw answers match the injected cause 100% (15 of 15) on `outage-story`, 37% (10 of 27) on `both-outage` and 81% (13 of 16) on `timeout-storm`. Its severity matches the definition 0% (0 of 15) on `outage-story`, 37% and 88%.
- **So the rules answer carries the product.** The rules answer replaced the model's in 67% of classify steps (39 of 58), and in 100% on `outage-story`. This is the design working as decided in ADR-0013 and ADR-0019 decision 2, and it is also the honest reading: on this model the agent's accuracy comes from the rules, and the model adds wording.
- **Wording check.** The model's wording was dropped for contradicting a stored fact in 14% of checked evaluations (3 of 22), all in `timeout-storm`.
- **Limits.** Three model repeats and one rules run per scenario is a small sample; the tolerance is a range, not a confidence interval. One small local model was tested. The REL-77 fixes removed the re-proposal loop (0 proposals after a lift, 27 before) and did not improve the model's severity.

## 2.1 Stated limit: the model drafts, the rules decide

Owner decision 2026-11-18: this is documented as a limit of the agent, not turned into a follow-on task, and Phase 6 closes on it. In plain words:

- The local model (`granite3.3:2b`) writes a draft cause and severity and the wording. The rules decide what is stored and shown. When the model disagrees with the rules, the rules answer wins and the reason is recorded.
- So the agent's accuracy in this review is the accuracy of the rules. The model does not make the agent more accurate here; it adds wording, and that wording is dropped when it contradicts a stored fact.
- The rules have their own limit: on `both-outage` they call an injected outage `mixed` for processor A (cause 0.50 on both stacks).
- Any claim about the agent must say it was measured on synthetic seeded scenarios with one small local model and three repeats. A larger model, or a prompt that moved the severity score, would need a new evaluation and a new decision before the limit is lifted.

## 3. The replay

- Recording: `scripts/record_replay.py` ran the seeded story (seed 66, 90 payments) on a clean stack through the console's own endpoints; the file is versioned `relay-replay/1`, 1.46 MiB, rules path, with the agent run completed and all three actions executed. Approvals are scripted after 5 seconds and the replay says so.
- Static build: made from a staged copy without the route handlers or proxy; `_headers` sets a per-page content security policy with script hashes. A scan test fails on keys, internal host names, emails or phone-like numbers in the recording or the build.
- Dependency: Next.js moved from 16.4.3 to 16.4.6 for GHSA-mfr8-8qww-v76h (owner-approved; ADR-0011 and ADR-0007 amended); `npm audit` reports 0 vulnerabilities.
- Not done here: nothing is hosted. Pages settings are in `docs/guides/replay.md`.

## 4. Other evidence

- Frontend: lint clean; Vitest 397 passed (32 files), run 2026-11-18 on the rebased branch.
- CI: GitHub Actions run 44382920401 on `main` at `60a26ef` (REL-75 squash merge, #498) concluded `success`: `gh run list --branch main --limit 1 --json conclusion --jq '.[0].conclusion'`. The REL-76 pull request changes documents only; its own checks are on the pull request.
- Not rerun for this review: a fresh live-stack agent evaluation (the 20 recorded runs are from REL-77) and the full live-stack e2e suite locally (CI runs it).

## 5. Open items for the owner

1. Approve merging the REL-76 pull request (#498 is merged, `60a26ef`).
2. Say yes or no to publishing the replay on Cloudflare Pages (REL-76.3); the README states the replay as built and not hosted until then.
3. Say yes or no to refreshing the public copy `relay-payments` (REL-76.2: noreply author, fast-forward only, lessons L-081 and L-092).

## 6. Refresh 2026-12-02 (fresh evidence after REL-78 and the hosted replay)

Run on branch `worker/rel-1` at `main` `802b8bf`, which includes REL-78 (#506, `36ab487`), the prefetch fix (#507, `20b7fe7`) and the replay publish (REL-76.3, #500, `ad09612`). This section supersedes the "nothing is hosted" statements above.

| Check | Command | Result |
|---|---|---|
| Frontend lint | `npm --prefix frontend run lint` | Clean |
| Format | `npm --prefix frontend run format:check` | All files use Prettier style |
| Types | `npm --prefix frontend run typecheck` | Clean |
| Unit tests | `npm --prefix frontend test` | 34 files, 423 passed, 5 skipped (was 397 passed on 2026-11-18) |
| Dependency audit | `npm --prefix frontend audit` | 0 vulnerabilities |
| Replay build and leak scan | `npm --prefix frontend run build:replay` | Built; scan 21 of 21 passed |
| CI on `main` | `gh run list --branch main --limit 1 --json conclusion,headSha` | `success` at `802b8bf` |

- Hosted replay: https://relay-replay.pages.dev/ is live (owner yes 2026-12-01) and opens with the browser simulation (REL-78); the README links it.
- Not rerun (needs Docker and a running stack): backend and simulator lint, types and pytest; `python scripts/smoke_stack.py`; `npm --prefix frontend run e2e` and `e2e:replay`; a fresh live-stack agent evaluation. CI covers the first three on `main`; the evaluation numbers in section 2 are unchanged from REL-77.
- Still open (owner): REL-76.2, refresh of the public copy `relay-payments` (noreply author, fast-forward only, L-081, L-092); owner approval of this exit review. The progress board was republished at 68 of 69 on 2026-12-02.
