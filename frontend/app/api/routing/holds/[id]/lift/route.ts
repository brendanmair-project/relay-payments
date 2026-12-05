import { errorResponse, forwardToApi, isSameOrigin, isUuid, notFound } from "../../../../../lib/upstream";

export const dynamic = "force-dynamic";

// Only POST is exported. The API answers 409 hold_not_active when the hold already ended.
export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  if (!isSameOrigin(request)) return errorResponse(403, "forbidden_origin", "Cross-origin requests are not allowed");
  const { id } = await params;
  if (!isUuid(id)) return notFound();
  return forwardToApi(`/routing/holds/${id}/lift`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ lifted_by: "console" }),
  });
}
