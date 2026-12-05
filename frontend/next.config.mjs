import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// The static replay build (REL-75, `npm run build:replay`) sets NEXT_PUBLIC_RELAY_REPLAY=1: a static export with no server
// routes, built from a staged copy of the app (scripts/build-replay.mjs). Without the flag nothing changes.
const replay = process.env.NEXT_PUBLIC_RELAY_REPLAY === "1";

/** @type {import('next').NextConfig} */
const nextConfig = {
  poweredByHeader: false,
  ...(replay
    ? {
        output: "export",
        env: { RELAY_REPLAY: "1" },
        // The staged copy lives in frontend/.replay-build and resolves packages from frontend/node_modules.
        turbopack: { root: resolve(dirname(fileURLToPath(import.meta.url)), "..") },
      }
    : {}),
};
export default nextConfig;
