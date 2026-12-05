import { mkdirSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { runningRun } from "../fixtures/agent";
import { apiKey, createIncident, resolveOpenIncidents, type IncidentRow } from "./helpers";

// REL-72: the live agent view against the docker compose stack. The agent service investigates a manual incident
// with the model unreachable (rules answer), recommends triage and waits; the console approves it. The "running"
// state is a transient one, so that state is served from a captured run through page.route; idle and waiting are real.
test.describe.configure({ mode: "serial" });

const title = `e2e agent incident ${Date.now()}`;
let incident: IncidentRow;
const SIZES = [
  { name: "1280", width: 1280, height: 900 },
  { name: "375", width: 375, height: 812 },
  { name: "320", width: 320, height: 640 },
] as const;
const SHOTS = process.env.REL72_SHOTS;

async function expectClean(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
}

async function shot(page: Page, name: string) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`), fullPage: true });
}

test.beforeAll(async () => {
  await resolveOpenIncidents("A");
  await resolveOpenIncidents("B");
});

test.afterAll(async () => {
  await resolveOpenIncidents("B");
});

for (const size of SIZES) {
  test(`idle: axe reports no violations at ${size.name} px and the page does not scroll sideways`, async ({ page }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto("/");
    await expect(page.getByRole("status", { name: "Agent status" })).toHaveText(/No open incident: the agent is idle/, {
      timeout: 30_000,
    });
    await expect(page.getByRole("region", { name: "Operations", exact: true })).toContainText(
      "No open incidents: the agent is idle.",
    );
    await expectClean(page);
    if (size.width !== 320) await shot(page, `home-idle-${size.name}`);
  });
}

test("a manual incident gets an agent run that waits for approval, and the console approves it", async ({ page }) => {
  test.setTimeout(120_000);
  incident = await createIncident("B", title);
  await page.goto(`/incidents/${incident.id}`);
  const status = page.getByRole("status", { name: "Agent status" });
  await expect(status).toHaveText(/Waiting for your approval/, { timeout: 60_000 });
  const card = page.getByRole("group", { name: "Action: Triage the incident" });
  await expect(card).toBeVisible();
  // The rules sentence leads; a model's wording would be labelled below it (the model is unreachable here).
  await expect(card).toContainText("The incident is detected, so the first step is to triage it.");
  await expect(page.getByRole("list", { name: "Agent steps" }).getByText("Gather evidence")).toBeVisible();
  await expect(page.getByRole("list", { name: "Agent steps" }).getByText(/Rules/).first()).toBeVisible();
  await shot(page, "incident-waiting-approval-desktop");

  await card.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText(/Done: The incident is now triaged/)).toBeVisible();
  await expect(page.getByText("Triaged", { exact: true }).first()).toBeVisible();
});

test("the key never reaches the browser and a cross-site approve is refused", async ({ page, playwright }) => {
  const key = apiKey();
  const seen: string[] = [];
  page.on("response", async (res) => {
    if (res.url().includes("/api/")) seen.push(`${JSON.stringify(res.headers())}${await res.text().catch(() => "")}`);
  });
  await page.goto(`/incidents/${incident.id}`);
  await expect(page.getByRole("list", { name: "Agent steps" })).toBeVisible();
  expect(await page.content()).not.toContain(key);
  expect(seen.join("\n")).not.toContain(key);
  const ctx = await playwright.request.newContext({ baseURL: "http://localhost:3000" });
  const id = "00000000-0000-4000-8000-000000000001";
  const res = await ctx.post(`/api/agent/runs/${id}/actions/${id}/approve`, {
    headers: { "Sec-Fetch-Site": "cross-site", "Content-Type": "application/json" },
    data: {},
  });
  expect(res.status()).toBe(403);
  const host = await ctx.get("/api/agent/runs", { headers: { Host: "evil.example" } });
  expect(host.status()).toBe(403);
  await ctx.dispose();
});

for (const size of SIZES) {
  test(`waiting for approval: axe reports no violations at ${size.name} px`, async ({ page }) => {
    // A new manual incident on Processor A: its run recommends triage and waits for a person.
    const second = await createIncident("A", `e2e agent waiting ${size.name} ${Date.now()}`);
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto(`/incidents/${second.id}`);
    await expect(page.getByRole("status", { name: "Agent status" })).toHaveText(/Waiting for your approval/, {
      timeout: 60_000,
    });
    await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
    await expectClean(page);
    if (size.width !== 320) await shot(page, `incident-waiting-approval-${size.name}`);
    await resolveOpenIncidents("A");
  });
}

for (const size of SIZES) {
  test(`running: axe reports no violations at ${size.name} px`, async ({ page }) => {
    const listItem = { ...runningRun, step_count: runningRun.steps.length, pending_action_count: 0 };
    await page.route("**/api/agent/runs?*", (route) => route.fulfill({ json: { items: [listItem] } }));
    await page.route(/\/api\/agent\/runs\/[0-9a-f-]{36}(\?.*)?$/, (route) => route.fulfill({ json: runningRun }));
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto(`/incidents/${incident.id}`);
    await expect(page.getByRole("status", { name: "Agent status" })).toHaveText(/Investigating/);
    await expectClean(page);
    if (size.width !== 320) await shot(page, `incident-running-${size.name}`);
  });
}

test("the console home shows the operations dashboard with the waiting action", async ({ page }) => {
  const second = await createIncident("A", `e2e agent dashboard ${Date.now()}`);
  for (const size of SIZES.slice(0, 2)) {
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto("/");
    const ops = page.getByRole("region", { name: "Operations", exact: true });
    const row = ops.getByRole("listitem", { name: second.title });
    await expect(row).toContainText("Agent: Waiting for your approval", { timeout: 60_000 });
    await expect(row).toContainText("Severity:");
    // The panel next to it follows the run that needs a person, not another open incident that is only watching.
    const panel = page.getByRole("region", { name: "AI operations agent" });
    await expect(panel.getByRole("status", { name: "Agent status" })).toHaveText(/Waiting for your approval/);
    await expect(panel.getByRole("button", { name: "Approve" })).toBeVisible();
    await expect(ops.getByRole("group", { name: "Actions waiting for approval" })).toContainText(/[1-9]/);
    await shot(page, `home-operations-${size.name}`);
  }
  await resolveOpenIncidents("A");
});
