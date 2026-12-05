import { ReplayClock } from "./clock";
import type { ReplayDoc } from "./format";
import { createReplayFetch } from "./shim";

export const RECORDING_URL = "/replay/story.json";
export const clock = new ReplayClock();

let installed = false;
let loading: Promise<ReplayDoc> | null = null;

/** The recording, read once from the static origin (the only network request the replay makes besides its own files). */
export function loadRecording(realFetch: typeof fetch = window.fetch.bind(window)): Promise<ReplayDoc> {
  loading ??= realFetch(RECORDING_URL).then(async (res) => {
    if (!res.ok) throw new Error("recording");
    const doc = (await res.json()) as ReplayDoc;
    clock.setDuration(doc.duration_ms);
    return doc;
  });
  return loading;
}

/** Replaces window.fetch before any component fetches. A page opened directly (not the home page) shows the end state. */
export function installReplay(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;
  const real = window.fetch.bind(window);
  if (window.location.pathname.replace(/\/+$/, "") !== "") clock.parkAtEnd();
  window.fetch = createReplayFetch({ load: () => loadRecording(real), clock, passthrough: real });
}
