import { mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

// REL-75: the built static replay (npm run build:replay), served locally with its generated _headers. The replay
// plays the recorded story in real time, so the full run takes as long as the recording (about three minutes).
const SIZES = [
  { name: "1280", width: 1280, height: 900 },
  { name: "375", width: 375, height: 812 },
  { name: "320", width: 320, height: 640 },
] as const;
const SHOTS = process.env.REL75_SHOTS;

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

// Every request the page makes, so the test can prove none leaves the static origin and none goes to /api.
function watchRequests(page: Page) {
  const seen: string[] = [];
  const problems: string[] = [];
  page.on("request", (r) => seen.push(r.url()));
  page.on("console", (m) => {
    if (m.type() === "error" && !m.text().startsWith("Failed to load resource")) problems.push(`console: ${m.text()}`);
  });
  page.on("response", (r) => {
    if (r.status() >= 400) problems.push(`${r.status()} ${r.url()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  return { seen, problems };
}

for (const size of SIZES) {
  test(`idle replay: axe reports no violations at ${size.name} px and the page does not scroll sideways`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto("/");
    await expect(page.getByRole("region", { name: "Recorded replay" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Run the outage demo" })).toBeEnabled();
    await expectClean(page);
    await shot(page, `replay-idle-${size.name}`);
  });
}

// REL-78: the simulated run at the top. Everything runs in the browser: no request leaves the static origin.
for (const size of SIZES) {
  test(`simulated run at ${size.name} px: the before/after panel, Generate and a shared link, axe clean`, async ({
    page,
  }) => {
    const { seen, problems } = watchRequests(page);
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto("/");
    const h1 = page.getByRole("heading", { level: 1 });
    await expect(h1).toContainText(/static routing approved \d+% of payments\. Relay approved \d+%/);
    const kpis = page.getByRole("group", { name: "Result of the run" });
    await expect(kpis).toContainText("Without Relay (static routing)");
    await expect(kpis).toContainText("With Relay");
    await expect(kpis).toContainText("Payments saved");
    await expect(page.getByText(/simulated in your browser/i).first()).toBeVisible();
    await expect(page.getByRole("img", { name: /success rate over time/i })).toBeVisible();
    await expectClean(page);
    await shot(page, `sim-default-${size.name}`);

    // Generate a new run from another seed and another outage.
    await page.getByRole("textbox", { name: "Seed" }).fill("8");
    await page.getByLabel("Processor that goes down").selectOption("B");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await expect(page.getByText(/Simulated, seed 8/)).toBeVisible();
    await expect(page.getByText(/Processor B is the backup/)).toBeVisible();
    expect(page.url()).toContain("seed=8");
    await page.getByText("Show the numbers as a table").click();
    await expect(page.getByRole("table")).toBeVisible();
    await expectClean(page);
    await shot(page, `sim-run-${size.name}`);

    // A bad seed shows an error and keeps the page working.
    await page.getByRole("textbox", { name: "Seed" }).fill("abc");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    await expect(page.getByRole("region", { name: "Generate a new run" }).getByRole("alert")).toContainText(/seed/i);
    await expectClean(page);

    // A shared link restores the run.
    await page.goto("/#seed=9&out=A&start=60&len=120&sev=80&vol=500&fail=10");
    await expect(page.getByRole("textbox", { name: "Seed" })).toHaveValue("9");
    await expect(page.getByText(/Simulated, seed 9/)).toBeVisible();

    const origin = new URL(page.url()).origin;
    expect(seen.filter((u) => !u.startsWith(origin))).toEqual([]);
    expect(seen.filter((u) => new URL(u).pathname.startsWith("/api"))).toEqual([]);
    expect(problems).toEqual([]);
  });
}

test("plays the recorded story to the end with the same captions, in order", async ({ page }) => {
  test.setTimeout(420_000);
  const { seen, problems } = watchRequests(page);
  await page.goto("/");
  const story = page.getByRole("region", { name: "Outage story" });
  const step = story.getByRole("status", { name: "Story step" });
  await page.evaluate(() => {
    const el = document.querySelector('[aria-label="Story step"]')!;
    const captions: string[] = [];
    const push = () => {
      const text = (el.textContent ?? "").trim();
      if (text && captions.at(-1) !== text) captions.push(text);
    };
    new MutationObserver(push).observe(el, { childList: true, characterData: true, subtree: true });
    (window as unknown as { __captions: string[] }).__captions = captions;
  });
  await story.getByRole("button", { name: "Run the outage demo" }).click();
  await expect(step).toHaveText("Payments flowing");
  await expect(page.getByRole("status", { name: "Agent status" })).toContainText(/Waiting for your approval/, {
    timeout: 300_000,
  });
  await expect(page.getByRole("button", { name: "Approve" })).toBeDisabled();
  await expect(page.getByText("Recorded run: approvals were made by a script.")).toBeVisible();
  await shot(page, "replay-waiting-1280");
  await expect(step).toHaveText("Money recovered", { timeout: 300_000 });
  const captions = await page.evaluate(() => (window as unknown as { __captions: string[] }).__captions);
  const order = [
    "Payments flowing",
    "Processor A failing",
    "Relay routing to Processor B",
    "The AI agent investigates: it gathers evidence, classifies severity and recommends a fix",
    "Waiting for your approval: nothing runs until you approve",
    "Money recovered",
  ];
  let from = -1;
  for (const caption of order) {
    const at = captions.indexOf(caption, from + 1);
    expect(at, `${caption} after position ${from} in ${JSON.stringify(captions)}`).toBeGreaterThan(from);
    from = at;
  }
  const protectedFigure = page.getByRole("group", { name: "Protected by failover" }).locator(".big").first();
  await expect(protectedFigure).not.toHaveText("0", { timeout: 30_000 });
  expect(Number(await protectedFigure.textContent())).toBeGreaterThan(0);
  await expect(page.getByText(/estimated: without failover/i).first()).toBeVisible();
  await expect(page.getByText(/synthetic/i).first()).toBeVisible();
  await expectClean(page);
  await shot(page, "replay-end-1280");

  const origin = new URL(page.url()).origin;
  expect(seen.filter((u) => !u.startsWith(origin))).toEqual([]);
  expect(seen.filter((u) => new URL(u).pathname.startsWith("/api"))).toEqual([]);
  expect(problems).toEqual([]);
});

// A page opened directly shows the recording as it ended: a failed payment has its timeline and its explanation.
function ids(kind: "payments" | "incidents"): string[] {
  const doc = JSON.parse(readFileSync(join(__dirname, "..", "..", "replay", "story.json"), "utf8")) as {
    series: Record<string, unknown>;
  };
  const pattern = new RegExp(`^/api/${kind}/([0-9a-f-]{36})$`);
  return Object.keys(doc.series).flatMap((k) => pattern.exec(k)?.[1] ?? []);
}

test("a payment page and an incident page open from the static build and stay clean", async ({ page }) => {
  const { seen, problems } = watchRequests(page);
  const origin = "http://127.0.0.1:4173";
  await page.goto(`/payments/${ids("payments")[0]}`);
  await expect(page.getByRole("heading", { name: "Relay" }).first()).toBeVisible();
  await expect(page.getByText("Timeline").first()).toBeVisible({ timeout: 15_000 });
  await expectClean(page);
  await page.goto(`/incidents/${ids("incidents")[0]}`);
  await expect(page.getByRole("heading", { name: "Relay" }).first()).toBeVisible();
  await expectClean(page);
  expect(seen.filter((u) => !u.startsWith(origin))).toEqual([]);
  expect(problems).toEqual([]);
});

for (const size of [SIZES[1], SIZES[2]]) {
  test(`mid-story at ${size.name} px: axe clean and no sideways scroll`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: size.width, height: size.height });
    await page.goto("/");
    await page.getByRole("button", { name: "Run the outage demo" }).click();
    await page.getByRole("button", { name: "Speed 2x" }).click();
    await expect(page.getByRole("status", { name: "Story step" })).toHaveText(/Processor A failing|Relay routing/, {
      timeout: 100_000,
    });
    await expectClean(page);
    await shot(page, `replay-running-${size.name}`);
  });
}
