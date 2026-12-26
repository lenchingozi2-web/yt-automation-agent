import { NextResponse } from "next/server";
import { errorResponse, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";
import { inventory, mutateAsset, normalizeR2Tags, readAssetPreview, updateAssetMetadata, uploadAsset } from "@/src/lib/studio-r2";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const { client } = await studioContext(request);
    const url = new URL(request.url);
    const previewKey = url.searchParams.get("preview");
    if (previewKey) {
      const { bytes, contentType } = await readAssetPreview(previewKey);
      return new NextResponse(Buffer.from(bytes), {
        status: 200,
        headers: { "Content-Type": contentType, "Cache-Control": "private, max-age=300" },
      });
    }
    const folder = url.searchParams.get("folder") || undefined;
    const query = url.searchParams.get("q") || undefined;
    return NextResponse.json(await inventory(client, { folder, query }), { headers: { "Cache-Control": "no-store" } });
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
      const originalFilename = String(form.get("filename") || file.name || form.get("display_name") || "asset");
      const label = String(form.get("label") || form.get("display_name") || "").trim() || undefined;
      const notes = String(form.get("notes") || "").trim() || undefined;
      const rawTags = String(form.get("tags") || "");
      let parsedTags: unknown = rawTags;
      if (rawTags.trim().startsWith("[")) {
        try { parsedTags = JSON.parse(rawTags) as unknown; } catch { parsedTags = rawTags; }
      }
      const tags = normalizeR2Tags(parsedTags);
      const asset = await uploadAsset(client, folder, originalFilename, file.type, Buffer.from(await file.arrayBuffer()), tags, { label, notes });
      return NextResponse.json({ ok: true, asset, message: "Asset uploaded to R2." });
    }
    const body = await request.json() as {
      action?: string; id?: string; key?: string; file_key?: string; size_bytes?: number;
      pinned?: boolean; label?: unknown; tags?: unknown; notes?: unknown;
    };
    return NextResponse.json(await mutateAsset(client, String(body.action || ""), String(body.id || ""), body.pinned, {
      key: body.key, file_key: body.file_key, size_bytes: body.size_bytes, label: body.label, tags: body.tags, notes: body.notes,
    }));
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}

export async function PATCH(request: Request) {
  try {
    const { client } = await studioContext(request);
    const body = await request.json() as {
      id?: string; key?: string; file_key?: string; size_bytes?: number;
      label?: unknown; tags?: unknown; notes?: unknown;
    };
    return NextResponse.json(await updateAssetMetadata(client, {
      id: body.id, key: body.key, file_key: body.file_key, size_bytes: body.size_bytes,
    }, {
      label: body.label, tags: body.tags, notes: body.notes,
    }), { headers: { "Cache-Control": "no-store" } });
  } catch (error) { return NextResponse.json(errorResponse(error), { status: statusFor(error) }); }
}
