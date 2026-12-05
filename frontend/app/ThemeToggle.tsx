"use client";

import { useSyncExternalStore } from "react";

// Style guide section 4.1: follow the system theme and let the user override it; the choice is stored locally.
// The stored choice is applied before the first paint by THEME_SCRIPT in layout.tsx; this button only reads and
// changes it. useSyncExternalStore renders "system" on the server and during hydration, then the stored choice, so
// the server HTML and the first client render match.
type Choice = "system" | "light" | "dark";
const KEY = "relay-theme";
const EVENT = "relay-theme-change";
const NEXT: Record<Choice, Choice> = { system: "light", light: "dark", dark: "system" };

function read(): Choice {
  try {
    const saved = window.localStorage.getItem(KEY);
    return saved === "light" || saved === "dark" ? saved : "system";
  } catch {
    return "system"; // Storage can be blocked; the system theme still applies.
  }
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

function choose(choice: Choice): void {
  if (choice === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", choice);
  try {
    if (choice === "system") window.localStorage.removeItem(KEY);
    else window.localStorage.setItem(KEY, choice);
  } catch {
    // Not stored: the choice lasts for this visit.
  }
  window.dispatchEvent(new Event(EVENT));
}

export default function ThemeToggle() {
  const choice = useSyncExternalStore(subscribe, read, (): Choice => "system");
  return (
    <button type="button" className="theme-toggle" onClick={() => choose(NEXT[choice])}>
      Theme: {choice}
    </button>
  );
}
