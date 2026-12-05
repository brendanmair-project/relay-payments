import { errorResponse, forwardToApi, isSameOrigin, isUuid, notFound } from "../../../../../../../lib/upstream";

export const dynamic = "force-dynamic";

// Only POST is exported: Next.js answers 405 to every other method. The API decides whether the action may run
// (pending, not expired, still allowed) and answers 409 otherwise; this route holds the key and checks the origin.
export async function POST(request: Request, { params }: { params: Promise<{ id: string; actionId: string }> }) {
  if (!isSameOrigin(request)) return errorResponse(403, "forbidden_origin", "Cross-origin requests are not allowed");
  const { id, actionId } = await params;
  if (!isUuid(id) || !isUuid(actionId)) return notFound();
  return forwardToApi(`/agent/runs/${id}/actions/${actionId}/approve`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ decided_by: "console" }),
  });
}
