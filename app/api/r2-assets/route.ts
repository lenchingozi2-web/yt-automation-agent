import { NextResponse } from "next/server";
import { errorResponse, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";
import { inventory, mutateAsset, uploadAsset } from "@/src/lib/studio-r2";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const { client } = await studioContext(request);
    return NextResponse.json(await inventory(client), { headers: { "Cache-Control": "no-store" } });
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}

export async function POST(request: Request) {
  try {
    const { client } = await studioContext(request);
    const type = request.headers.get("content-type") || "";
    if (type.includes("multipart/form-data")) {
      const contentLength = Number(request.headers.get("content-length") || 0);
      if (contentLength > 302 * 1024 * 1024) throw new StudioRequestError("Upload request exceeds the 300 MiB file limit.", 413);
      const form = await request.formData();
      const file = form.get("file");
      if (!(file instanceof File)) throw new StudioRequestError("Choose a file to upload.", 400);
      const folder = String(form.get("folder") || "");
      const displayName = String(form.get("display_name") || file.name);
      const tags = String(form.get("tags") || "").split(",").map((value) => value.trim()).filter(Boolean);
      const asset = await uploadAsset(client, folder, displayName, file.type, Buffer.from(await file.arrayBuffer()), tags);
      return NextResponse.json({ ok: true, asset, message: "Asset uploaded to R2." });
    }
    const body = await request.json() as { action?: string; id?: string; pinned?: boolean };
    return NextResponse.json(await mutateAsset(client, String(body.action || ""), String(body.id || ""), body.pinned));
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}
