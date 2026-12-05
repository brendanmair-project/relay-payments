// True only in the static replay build (`npm run build:replay`): next.config.mjs inlines RELAY_REPLAY from the build
// flag, so the live console never takes the replay paths.
export const REPLAY = process.env.RELAY_REPLAY === "1";
