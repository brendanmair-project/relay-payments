import { forwardToApi, isUuid, notFound } from "../../../../lib/upstream";

export const dynamic = "force-dynamic";

// The live view polls this with after_seq, so each poll returns only the steps written since the last one.
export async function GET(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!isUuid(id)) return notFound();
  const afterSeq = new URL(request.url).searchParams.get("after_seq");
  const query = afterSeq === null ? "" : `?after_seq=${encodeURIComponent(afterSeq)}`;
  return forwardToApi(`/agent/runs/${id}${query}`);
}
