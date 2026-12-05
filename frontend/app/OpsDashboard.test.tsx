import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import OpsDashboard from "./OpsDashboard";
import {
  HOLD_ID,
  INCIDENT_ID,
  RUN_ID,
  holdsActive,
  holdsEmpty,
  incidentsList,
  listRunning,
  listWaiting,
} from "../tests/fixtures/agent";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const server = {
  incidents: incidentsList as unknown,
  runs: listWaiting as unknown,
  holds: holdsEmpty as unknown,
  fail: false,
  lift: { status: 200, body: { id: HOLD_ID } } as { status: number; body: unknown },
  posts: [] as string[],
};
const fetchMock = vi.fn();

beforeEach(() => {
  server.incidents = incidentsList;
  server.runs = listWaiting;
  server.holds = holdsEmpty;
  server.fail = false;
  server.lift = { status: 200, body: { id: HOLD_ID } };
  server.posts = [];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      server.posts.push(url);
      return json(server.lift.body, server.lift.status);
    }
    if (server.fail) return json({}, 503);
    if (url.startsWith("/api/incidents")) return json(server.incidents);
    if (url.startsWith("/api/agent/runs")) return json(server.runs);
    if (url === "/api/routing/holds") return json(server.holds);
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const dashboard = () => render(<OpsDashboard intervalMs={20} />);

describe("OpsDashboard", () => {
  it("shows the open incident with its severity, the agent's status and the action waiting", async () => {
    dashboard();
    const section = await screen.findByRole("region", { name: "Operations" });
    const row = await within(section).findByRole("listitem", { name: /Processor A is being avoided by routing/ });
    expect(within(row).getByRole("link", { name: "Processor A is being avoided by routing" })).toHaveAttribute(
      "href",
      `/incidents/${INCIDENT_ID}`,
    );
    expect(row).toHaveTextContent("Severity: SEV2");
    expect(row).toHaveTextContent("Agent: Waiting for your approval");
    expect(row).toHaveTextContent("1 action waiting for approval");
    expect(within(row).getByRole("link", { name: "Review the action" })).toHaveAttribute(
      "href",
      `/incidents/${INCIDENT_ID}`,
    );
  });

  it("labels the headline figures", async () => {
    dashboard();
    const section = await screen.findByRole("region", { name: "Operations" });
    expect(await within(section).findByRole("group", { name: "Open incidents" })).toHaveTextContent("1");
    expect(within(section).getByRole("group", { name: "Actions waiting for approval" })).toHaveTextContent("1");
    expect(within(section).getByRole("group", { name: "Processor hold" })).toHaveTextContent("No processor hold");
  });

  it("says Investigating, and that the severity is not known yet, while the agent runs", async () => {
    server.runs = {
      items: [{ ...listRunning.items[0], severity: null, cause: null, confidence: null }],
    };
    dashboard();
    const row = await screen.findByRole("listitem", { name: /Processor A is being avoided/ });
    expect(row).toHaveTextContent("Severity: not classified yet");
    expect(row).toHaveTextContent("Agent: Investigating");
    expect(row).not.toHaveTextContent("waiting for approval");
  });

  it("says the agent has not started when an incident has no run", async () => {
    server.runs = { items: [] };
    dashboard();
    const row = await screen.findByRole("listitem", { name: /Processor A is being avoided/ });
    expect(row).toHaveTextContent("Agent: not started yet");
  });

  it("says there is nothing open and the agent is idle when every incident is resolved", async () => {
    server.incidents = { items: [{ ...incidentsList.items[0], status: "resolved" }] };
    dashboard();
    expect(await screen.findByText("No open incidents: the agent is idle.")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Open incidents" })).toHaveTextContent("0");
  });

  it("shows the active hold with its end time and lifts it with a same-origin POST", async () => {
    server.holds = holdsActive;
    dashboard();
    expect(await screen.findByText("Processor A held until 2026-11-16 03:28:20Z")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Lift hold" }));
    expect(await screen.findByText("Hold lifted: Processor A takes new payments again.")).toBeInTheDocument();
    expect(server.posts).toEqual([`/api/routing/holds/${HOLD_ID}/lift`]);
  });

  it("explains a refused lift", async () => {
    server.holds = holdsActive;
    server.lift = { status: 409, body: { error: { code: "hold_not_active", message: "x", correlation_id: "c" } } };
    dashboard();
    fireEvent.click(await screen.findByRole("button", { name: "Lift hold" }));
    expect(
      await screen.findByText("Could not lift the hold: it had already ended or been lifted."),
    ).toBeInTheDocument();
  });

  it("says when the data cannot be loaded", async () => {
    server.fail = true;
    dashboard();
    expect(await screen.findByText(/Could not load the operations data/)).toBeInTheDocument();
  });

  it("uses the run id nowhere in the page text", async () => {
    dashboard();
    await screen.findByRole("listitem", { name: /Processor A is being avoided/ });
    expect(document.body.textContent).not.toContain(RUN_ID);
  });
});
