import { NextResponse } from "next/server";
import { deletePodcastVisualAsset, updatePodcastVisualAsset } from "@/src/lib/podcast-assets-server";
import { errorResponse, requestObject, statusFor, studioContext } from "@/src/lib/studio-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type RouteContext = { params: Promise<{ id: string }> };

export async function PATCH(request: Request, context: RouteContext) {
  try {
    const { client, userEmail } = await studioContext(request);
    const { id } = await context.params;
    const body = await requestObject(request);
    const result = await updatePodcastVisualAsset(client, userEmail, id, body);
    return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "podcast_assets_update"), { status: statusFor(error) });
  }
}

export async function DELETE(request: Request, context: RouteContext) {
  try {
    const { client, userEmail } = await studioContext(request);
    const { id } = await context.params;
    const result = await deletePodcastVisualAsset(client, userEmail, id);
    return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "podcast_assets_delete"), { status: statusFor(error) });
  }
}
