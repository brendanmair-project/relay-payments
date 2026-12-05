import { readFileSync } from "node:fs";
import { join } from "node:path";

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";

/**
 * Static params for the detail pages of the replay build: every id the recording has a detail route for. Empty in the
 * live console, where these pages render on demand. Server-side only (reads the recording at build time).
 */
export function replayIds(kind: "payments" | "incidents"): { id: string }[] {
  if (process.env.RELAY_REPLAY !== "1") return [];
  const doc = JSON.parse(readFileSync(join(process.cwd(), "replay", "story.json"), "utf8")) as {
    series: Record<string, unknown>;
  };
  const pattern = new RegExp(`^/api/${kind}/(${UUID})$`);
  return Object.keys(doc.series)
    .map((key) => pattern.exec(key)?.[1])
    .filter((id): id is string => id !== undefined)
    .map((id) => ({ id }));
}
