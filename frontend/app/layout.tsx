import type { ReactNode } from "react";

import "./globals.css";
import ReplayBoot from "./ReplayBoot";
import ThemeToggle from "./ThemeToggle";

// Applies the stored theme before the first paint so a chosen theme never flashes the other one. The replay build
// hashes this inline script into its Content-Security-Policy (scripts/build-replay.mjs).
const THEME_SCRIPT = `try{var t=localStorage.getItem("relay-theme");if(t==="light"||t==="dark")document.documentElement.setAttribute("data-theme",t)}catch(e){}`;

export const metadata = {
  title: { default: "Relay: payments console", template: "%s | Relay" },
  description: "Payment timelines, explanations and failover (synthetic data)",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body>
        <ReplayBoot />
        <div className="theme-bar">
          <ThemeToggle />
        </div>
        {children}
        <footer className="site-footer">
          <p>Synthetic data only: no real payments or card data. Part of the Relay portfolio project.</p>
        </footer>
      </body>
    </html>
  );
}
