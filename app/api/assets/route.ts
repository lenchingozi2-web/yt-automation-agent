import { NextResponse } from "next/server";
import {
  assertR2Capacity,
  buildAssetKey,
  createPresignedR2Url,
  deleteR2Asset,
  listR2Assets,
  r2Configured,
  uploadR2AssetDirect,
} from "@/src/lib/r2-assets";
import { R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES, type CustomAssetKind } from "@/src/lib/studio-limits";
import { customAssetsBucket } from "@/src/lib/cloudflare-runtime";
import { errorResponse, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";

function parseKind(value: unknown): CustomAssetKind {
  if (value === "image" || value === "video" || value === "sfx") return value;
  throw new StudioRequestError("Asset kind must be image, video, or sfx.", 400);
}

export async function GET(request: Request) {
  try {
    await studioContext(request);
    if (!r2Configured()) {
      return NextResponse.json({
        ok: true,
        configured: false,
        assets: [],
        usage: {
          usedBytes: 0,
          limitBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
          remainingBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
          percent: 0,
          count: 0,
        },
      }, { headers: { "Cache-Control": "no-store" } });
    }
    const data = await listR2Assets();
    return NextResponse.json({ ok: true, configured: true, ...data }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}

export async function POST(request: Request) {
  try {
    await studioContext(request);
    if (!r2Configured()) {
      throw new StudioRequestError("Cloudflare R2 credentials are not configured on the server yet.", 503);
    }

    const contentTypeHeader = request.headers.get("content-type") || "";
    if (contentTypeHeader.includes("multipart/form-data")) {
      const form = await request.formData();
      const file = form.get("file");
      if (!(file instanceof File)) throw new StudioRequestError("Select a file to upload.", 400);
      const kind = parseKind(form.get("kind"));
      const rawTags = String(form.get("tags") || "");
      const tags = rawTags.split(",").map((t) => t.trim()).filter(Boolean);
      const key = buildAssetKey(kind, file.name, tags);
      const bytes = new Uint8Array(await file.arrayBuffer());
      await uploadR2AssetDirect(key, bytes, file.type || "application/octet-stream");
      const data = await listR2Assets();
      return NextResponse.json({ ok: true, key, ...data }, { status: 201 });
    }

    const body = await request.json().catch(() => null) as Record<string, unknown> | null;
    if (!body) throw new StudioRequestError("Invalid asset upload request.", 400);
    const kind = parseKind(body.kind);
    const filename = typeof body.filename === "string" ? body.filename.trim() : "";
    if (!filename) throw new StudioRequestError("Filename is required.", 400);
    const sizeBytes = Number(body.sizeBytes);
    const contentType = typeof body.contentType === "string" && body.contentType.trim()
      ? body.contentType.trim()
      : "application/octet-stream";
    const tags = Array.isArray(body.tags)
      ? body.tags.map((t) => String(t).trim()).filter(Boolean)
      : typeof body.tags === "string"
        ? body.tags.split(",").map((t) => t.trim()).filter(Boolean)
        : [];

    const usage = await assertR2Capacity(sizeBytes);
    const key = buildAssetKey(kind, filename, tags);
    const uploadUrl = customAssetsBucket()
      ? `${new URL(request.url).origin}/api/assets?key=${encodeURIComponent(key)}&contentType=${encodeURIComponent(contentType)}`
      : await createPresignedR2Url("PUT", key, 900, contentType);
    return NextResponse.json({ ok: true, key, uploadUrl, usage }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Asset upload failed.";
    if (/safety limit reached/i.test(message)) {
      return NextResponse.json({ ok: false, error: message }, { status: 507 });
    }
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}

export async function PUT(request: Request) {
  try {
    await studioContext(request);
    if (!customAssetsBucket()) throw new StudioRequestError("Cloudflare R2 binding is not configured.", 503);
    const url = new URL(request.url);
    const key = url.searchParams.get("key")?.trim() || "";
    if (!key.startsWith("images/") && !key.startsWith("clips/") && !key.startsWith("sfx/")) {
      throw new StudioRequestError("Invalid custom asset key.", 400);
    }
    const contentType = url.searchParams.get("contentType") || request.headers.get("content-type") || "application/octet-stream";
    const bytes = new Uint8Array(await request.arrayBuffer());
    await uploadR2AssetDirect(key, bytes, contentType);
    return NextResponse.json({ ok: true, key }, { status: 201 });
  } catch (error) {
    const message = error instanceof Error ? error.message : "Asset upload failed.";
    if (/safety limit reached/i.test(message)) return NextResponse.json({ ok: false, error: message }, { status: 507 });
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}

export async function DELETE(request: Request) {
  try {
    await studioContext(request);
    if (!r2Configured()) {
      throw new StudioRequestError("Cloudflare R2 credentials are not configured.", 503);
    }
    const url = new URL(request.url);
    const key = url.searchParams.get("key")?.trim() || "";
    if (!key) throw new StudioRequestError("Asset key is required.", 400);
    await deleteR2Asset(key);
    const data = await listR2Assets();
    return NextResponse.json({ ok: true, deletedKey: key, ...data }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}
