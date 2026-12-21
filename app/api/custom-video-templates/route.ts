import { NextResponse } from "next/server";
import { errorResponse, requestObject, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";
import { DEFAULT_TEMPLATE, validateTemplate } from "@/src/lib/custom-video-templates";

export const dynamic = "force-dynamic";
export async function GET(request: Request) {
  try {
    const { client } = await studioContext(request);
    const { data, error } = await client.from("custom_video_templates").select("*").order("updated_at", { ascending: false });
    if (error) throw error;
    const templates = data?.length ? data : [{ ...DEFAULT_TEMPLATE, id: "default-ad-style" }];
    return NextResponse.json({ ok: true, templates }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}
export async function POST(request: Request) {
  try {
    const { client, userId } = await studioContext(request);
    const body = await requestObject(request);
    const template = validateTemplate(body.template ?? body);
    const { data, error } = await client.from("custom_video_templates").upsert({ ...template, user_id: userId, updated_at: new Date().toISOString() }, { onConflict: "user_id,name" }).select("*").single();
    if (error) throw error;
    return NextResponse.json({ ok: true, template: data });
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}
export async function DELETE(request: Request) {
  try {
    const { client } = await studioContext(request);
    const id = new URL(request.url).searchParams.get("id");
    if (!id) throw new StudioRequestError("Choose a template.", 400);
    const { error } = await client.from("custom_video_templates").delete().eq("id", id);
    if (error) throw error;
    return NextResponse.json({ ok: true, message: "Template deleted." });
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}
