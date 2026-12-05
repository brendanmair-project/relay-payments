import { errorResponse, forwardToApi, isSameOrigin, isUuid, notFound } from "../../../../../../../lib/upstream";

export const dynamic = "force-dynamic";

const MAX_REASON = 500;

export async function POST(request: Request, { params }: { params: Promise<{ id: string; actionId: string }> }) {
  if (!isSameOrigin(request)) return errorResponse(403, "forbidden_origin", "Cross-origin requests are not allowed");
  let reason: unknown;
  try {
    reason = ((await request.json()) as { reason?: unknown }).reason;
  } catch {
    return errorResponse(400, "malformed_request", "Body must be JSON");
  }
  const text = typeof reason === "string" ? reason.trim() : "";
  if (text.length < 1 || text.length > MAX_REASON)
    return errorResponse(422, "validation_failed", "reason must be 1 to 500 characters");
  const { id, actionId } = await params;
  if (!isUuid(id) || !isUuid(actionId)) return notFound();
  return forwardToApi(`/agent/runs/${id}/actions/${actionId}/reject`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ reason: text }),
  });
}
