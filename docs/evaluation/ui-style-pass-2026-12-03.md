# UI style pass: Relay frontend against the project UI style guide

Date: 2026-12-03. Branch `worker/relayui-1`. Scope: `frontend/` (live console and the static replay build). Guide: `docs/design/PROJECT-UI-STYLE-GUIDE.md` (untracked, section 9 checklist). Pages scored: `/`, `/incidents`, `/incidents/<id>`, `/analytics`, `/payments/<id>` of the replay build at 1280 and 375 px wide, light and dark. Screenshots: `out/ui-pass/before/` and `out/ui-pass/after/`. The live console shares every component with the replay; live-only states (loading, error with no backend) were checked by the existing unit tests.

## Method

`npm run build:replay`, served by `scripts/serve-replay.mjs`; `out/ui-pass/capture.mjs` takes full-page screenshots, runs axe, measures page overflow, counts pointer targets under 24 px and text under 14 px, and records the page `<title>`.

## Before: findings

| # | Page | Checklist item | Result | Fix |
|---|---|---|---|---|
| 1 | all | Tokens block in project, no hard-coded hex in components | Fail: own palette (`--fg`, `--hero-*`), 21 hex values in CSS, 11 in `SimCharts.tsx` | Guide tokens added; old names kept as aliases; chart colours from tokens |
| 2 | all | Light and dark themes, system setting, toggle | Fail: light only | Dark theme (system and manual) plus a Theme toggle that stores the choice |
| 3 | all | Type scale in rem, body 16 px, nothing readable under 14 px | Fail: body 14 px, 202 text elements under 14 px (12 and 13 px) on the home page, all in px | Scale tokens in rem; 12 and 13 px raised to 14 px; chart axis labels stay 12 px (allowed) |
| 4 | all | h1 size 30 px, 24 px on phones | Fail: h1 20 px | h1 24 px, 30 px from 40rem |
| 5 | all | Unique, descriptive `<title>` | Fail: every page titled "Relay" | Title per page, template `%s \| Relay` |
| 6 | all | Footer with data source | Fail: none | Footer landmark with the synthetic-data statement |
| 7 | all | Buttons 40 px high | Fail: 36 px | `--control-height` 40 px; simulator form buttons 44 px |
| 8 | all | Inputs 40 px, 2 px `--border-strong` border | Fail: default browser inputs | Shared input rule |
| 9 | all | Pointer targets 24 px (house 40) | Fail: 3 to 44 targets under 24 px per page (incident detail 44, inline nav links) | Header nav links padded; remaining inline links in sentences are an allowed exception |
| 10 | all | Focus ring token, `forced-colors` | Partial: ring colour was text colour | `--focus` ring, forced-colors rule |
| 11 | tables | Numbers right, tabular figures, header tint, row height | Partial: right-aligned, no tabular figures, 4 px padding | `tabular-nums` on tables and `.mono`, header tint, cell padding on the 4 px scale |
| 12 | all | Width max 90rem, side padding 1 / 1.5 rem | Partial: 1100 px, 12 px | `--page-max-data`, padding tokens |
| 13 | all | No page-level sideways scroll at 320 px | Pass (axe and overflow check, existing e2e) | none |
| 14 | all | axe: 0 serious issues | Pass | none |
| 15 | all | Status badges: icon, text, semantic colour, no truncation | Pass (icons and words existed) | Colours now guide status colours |
| 16 | all | Reduced motion respected | Pass (motion only in `no-preference`, tested) | none |
| 17 | all | Skip link, landmarks, one h1, headings in order | Pass on `/`; inner pages have no skip link | Not added: inner pages have one short header, left as is (reason below) |
| 18 | tables | Sticky header, pagination, sort, density, filters in URL, CSV export | Not applicable or deferred: the lists are short, fixed-size recent lists (20 rows, "Next page" on incident detail); no sort or filter UI exists. Adding them changes behaviour, which this pass must not do | Recorded as follow-up |
| 19 | charts | Titled, units, table alternative, 3:1 marks | Pass (the run chart has "Show the numbers as a table"); marks now from tokens | none |
| 20 | KPI | Label, value, unit, period, change in words | Pass on the value story and simulated run | none |
| 21 | all | Empty, loading, error states built | Pass (each region has all three, covered by unit tests) | none |
| 22 | replay | Marks recorded data; keyboard play, pause, step | Pass (banner with Play, Pause, Restart, Speed; no step control, recorded run only plays) | Step control is a feature, follow-up |
| 23 | all | "Last updated" visible | Partial: Latest payments shows it; other regions do not | Follow-up |

Before numbers (light, from `capture.mjs`): axe 0 violations on all 5 pages; targets under 24 px: home 7, incidents 3, incident 44, analytics 4, payment 1; text under 14 px: home 202, incidents 6, incident 147, analytics 74, payment 22; every title "Relay".

## After: results

Same script, same pages (replay build, 1280 and 375 px, light):

| Measure | Before | After |
|---|---|---|
| axe violations (5 pages x 2 widths) | 0 | 0 |
| Page-level sideways scroll | 0 | 0 |
| Pointer targets under 24 px (home / incidents / incident / analytics / payment) | 7 / 3 / 44 / 4 / 1 | 0 / 0 / 0 / 0 / 0 |
| Text elements under 14 px (home / incident / analytics) | 202 / 147 / 74 | 16 / 0 / 0 |
| Page titles | "Relay" on all pages | unique per page |
| Themes | light | light, dark (system and manual toggle) |

The 16 remaining home-page elements under 14 px are the 12 px chart axis and legend labels in the SVG charts, allowed by the guide (section 3.2). Screenshots in `out/ui-pass/after/` (git-ignored, local): every page at 1280 and 375, light and dark.

Changed (all in `frontend/`): `app/globals.css` (guide tokens with the old names as aliases, dark theme, type scale in rem, 40 px controls, focus ring, table figures and header, 24 px link targets, footer, theme bar); `app/SimCharts.tsx` (chart colours from tokens); `app/ThemeToggle.tsx` (new, no dependency); `app/layout.tsx` (title template, theme toggle, footer landmark); page titles in the four inner pages; `tests/unit/css-accessibility.test.ts` (resolves token aliases; new dark-theme and 3:1 border/focus checks).

Left undone, each with its reason:

- Item 17, skip link on inner pages: not added; each has a header of two links before `main`.
- Item 18, sort, filter, density, pagination, CSV export: new behaviour, outside this pass.
- Item 22, replay step control: a feature, not styling.
- Item 23, "Last updated" on every region: needs data-flow changes per component.
- Screen-reader pass and 400% zoom pass were not run; only axe, the 320 px overflow check and screenshots.
- Live (non-replay) pages were not screenshotted: they need the API stack; they share every component and stylesheet with the replay.
