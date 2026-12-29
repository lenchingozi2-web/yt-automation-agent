import { NextResponse } from "next/server";
import { approveOptimizationProposal } from "@/src/lib/studio-mcp";
import { errorResponse, statusFor, studioContext } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";

type RouteContext = { params: Promise<{ id: string }> };

export async function POST(request: Request, context: RouteContext) {
  try {
    const { client, userEmail } = await studioContext(request);
    const { id } = await context.params;
    const raw = await request.json().catch(() => ({}));
    const note = raw && typeof raw === "object" && !Array.isArray(raw) && typeof (raw as Record<string, unknown>).decision_note === "string"
      ? String((raw as Record<string, unknown>).decision_note)
      : undefined;
    const result = await approveOptimizationProposal(client, userEmail, id, { decisionNote: note });
    return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "jarvis_proposal_approve"), {
      status: statusFor(error),
      headers: { "Cache-Control": "no-store" },
    });
  }
}
