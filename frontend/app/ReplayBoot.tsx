"use client";

import { useEffect, useState } from "react";

import { REPLAY } from "./lib/replay/enabled";
import type { ClockState } from "./lib/replay/clock";
import { clock, installReplay, loadRecording } from "./lib/replay/install";

// Replay mode only: the fetch shim goes in while this module loads, before any component fetches.
if (REPLAY) installReplay();

const clockText = (ms: number) => `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

function Banner() {
  const [view, setView] = useState<{ state: ClockState; position: number; speed: number }>({
    state: "idle",
    position: 0,
    speed: 1,
  });
  const [duration, setDuration] = useState(0);
  const [path, setPath] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    loadRecording()
      .then((doc) => {
        if (!active) return;
        setDuration(doc.duration_ms);
        setPath(doc.path);
      })
      .catch(() => undefined);
    const timer = setInterval(
      () => setView({ state: clock.state, position: clock.position(), speed: clock.speed }),
      250,
    );
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  const playing = view.state === "playing";
  // A slim sticky bar, only while the recorded story plays or is paused (REL-78); the page's intro says what it is.
  if (view.state !== "playing" && view.state !== "paused") return null;
  return (
    <section aria-label="Recorded replay controls" className="replay-banner">
      <p>
        <strong>Recorded replay playing.</strong> Synthetic, pre-recorded
        {path ? ` (${path === "model" ? "answers written by the local model" : "answers from the rules"})` : ""}; the
        agent&apos;s approvals were made by a script.
      </p>
      <p className="replay-controls">
        <button type="button" onClick={() => (playing ? clock.pause() : clock.resume())}>
          {playing ? "Pause" : "Play"}
        </button>{" "}
        <button type="button" onClick={() => window.location.reload()}>
          Restart
        </button>{" "}
        <button
          type="button"
          aria-pressed={view.speed === 2}
          onClick={() => {
            clock.setSpeed(clock.speed === 2 ? 1 : 2);
            setView({ state: clock.state, position: clock.position(), speed: clock.speed });
          }}
        >
          Speed 2x
        </button>{" "}
        <span className="mono" role="timer" aria-label="Replay time">
          {`${clockText(view.position)} of ${clockText(duration)}`}
        </span>
      </p>
    </section>
  );
}

export default function ReplayBoot() {
  return REPLAY ? <Banner /> : null;
}
