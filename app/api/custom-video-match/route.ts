import { NextResponse } from "next/server";
import { normalizeDraft } from "@/src/lib/studio";
import { MAX_VIDEO_SCENES } from "@/src/lib/studio-limits";
import { errorResponse, requestObject, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";
import { normalizeCustomFillMode } from "@/src/lib/studio-custom-match";
import { matchCustomVideoScenesServer } from "@/src/lib/studio-custom-match-server";

export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  try {
    const { client } = await studioContext(request);
    const body = await requestObject(request);
    const rawScenes = body.scenes;
    if (!Array.isArray(rawScenes) || !rawScenes.length || rawScenes.length > MAX_VIDEO_SCENES) {
      throw new StudioRequestError("Provide between 1 and 160 scenes to match.", 400);
    }
    const normalized = normalizeDraft({
      scenes: rawScenes,
      custom_fill_mode: body.custom_fill_mode,
      footage_fill_mode: body.footage_fill_mode,
    });
    const mode = normalizeCustomFillMode(body.custom_fill_mode, body.footage_fill_mode);
    const { scenes, catalogCount } = await matchCustomVideoScenesServer(client, normalized.scenes, mode);
    return NextResponse.json({
      ok: true,
      custom_fill_mode: mode,
      catalog_count: catalogCount,
      scenes,
      message: catalogCount
        ? `Matched scenes against ${catalogCount} R2 ${catalogCount === 1 ? "asset" : "assets"} (manual pins preserved).`
        : "No R2 custom clips found; unmatched scenes follow your selected fill mode.",
    }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}
