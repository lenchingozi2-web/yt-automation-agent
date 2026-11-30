import { NextResponse } from "next/server";
import { normalizeVideo, promotionAvailable, promotionPending } from "@/src/lib/studio";
import { dispatchStudioAction, errorResponse, findVideo, jobIdOf, requestObject, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  try {
    const { client, userId } = await studioContext(request);
    const body = await requestObject(request);
    const id = jobIdOf(body.id);
    if (!id || !["start", "finish", "skip"].includes(String(body.action))) {
      throw new StudioRequestError("Choose a promotion action.", 400);
    }
    const original = await findVideo(client, id);
    if (!original) return NextResponse.json({ ok: true, message: "This Studio record has already been removed." });
    if (original.user_id && original.user_id !== userId) throw new StudioRequestError("Video not found.", 404);
    const video = normalizeVideo(original);
    if (!promotionPending(video)) {
      if (["completed", "skipped"].includes(video.promotion_status || "")) {
        await dispatchStudioAction("studio_maintenance.yml", { dry_run: "false" });
        return NextResponse.json({ ok: true, message: "Promotion already resolved; Studio cleanup requested.", video });
      }
      throw new StudioRequestError("Promotion is available only for confirmed YouTube uploads.", 409);
    }
    if (!promotionAvailable(video)) throw new StudioRequestError("Wait for the YouTube thumbnail to finish first.", 409);
    const scenes = typeof original.scenes === "string" ? JSON.parse(original.scenes) : original.scenes;
    if (!Array.isArray(scenes) || !scenes[0]?._studio) throw new StudioRequestError("This production has no promotion record.", 409);
    const state = body.action === "start" ? "in_progress" : body.action === "finish" ? "completed" : "skipped";
    const first = scenes[0];
    const meta = first._studio;
    if (meta.discard_requested_at) throw new StudioRequestError("This production is being deleted.", 409);
    const next = [{ ...first, _studio: { ...meta, promotion_status: state } }, ...scenes.slice(1)];
    // CAS: a concurrent cleanup/thumbnail retry must not be overwritten.
    let update = client.from("videos").update({ scenes: typeof original.scenes === "string" ? JSON.stringify(next) : next })
      .eq("id", id).eq("status", "completed").eq("scenes->0->_studio->>promotion_status", video.promotion_status!);
    if (original.updated_at) update = update.eq("updated_at", original.updated_at);
    const { data, error } = await update.select("*").maybeSingle();
    if (error) throw error;
    if (!data) throw new StudioRequestError("The production changed. Refresh and try again.", 409);
    const resolved = state !== "in_progress";
    const dispatched = resolved && await dispatchStudioAction("studio_maintenance.yml", { dry_run: "false" });
    const message = !resolved ? "Promotion tools ready." : state === "completed" ? "Promotion finished." : "Promotion skipped.";
    return NextResponse.json({ ok: true, video: normalizeVideo(data), message,
      note: resolved ? (dispatched ? "Studio cleanup started. Your YouTube upload is unchanged." :
        "Studio will finish cleanup at midnight WAT. Your YouTube upload is unchanged.") : undefined },
      { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    if (statusFor(error) >= 500) console.error("Studio promotion failed", error);
    return NextResponse.json(errorResponse(error), { status: statusFor(error), headers: { "Cache-Control": "no-store" } });
  }
}
