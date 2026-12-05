import { forwardToApi } from "../../../lib/upstream";

export const dynamic = "force-dynamic";

// Only the two filters the API accepts are passed on; anything else in the query string is dropped.
export async function GET(request: Request) {
  const incoming = new URL(request.url).searchParams;
  const outgoing = new URLSearchParams();
  for (const name of ["incident_id", "status"]) {
    const value = incoming.get(name);
    if (value !== null) outgoing.set(name, value);
  }
  const query = outgoing.toString();
  return forwardToApi(`/agent/runs${query ? `?${query}` : ""}`);
}
