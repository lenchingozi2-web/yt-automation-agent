import { NextResponse } from "next/server";
import { PODCAST_ASSET_MAX_BYTES, isValidPodcastAssetKey, validateImageUploadMeta } from "@/src/lib/podcast-assets";
import {
  assertPodcastAssetOwner,
  autoLabelPodcastAssetImage,
  findOwnedPodcastVisualAsset,
  readPodcastAssetBytesFromR2,
} from "@/src/lib/podcast-assets-server";
import { errorResponse, requestObject, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  try {
    const { client, userEmail } = await studioContext(request);
    const contentType = request.headers.get("content-type") || "";

    if (contentType.includes("multipart/form-data")) {
      const contentLength = Number(request.headers.get("content-length") || 0);
      if (contentLength > PODCAST_ASSET_MAX_BYTES + 2 * 1024 * 1024) {
        throw new StudioRequestError("Image exceeds the 12 MiB limit for AI Vision auto-labeling.", 413);
      }
      const form = await request.formData();
      const file = form.get("file");
      if (!(file instanceof File)) {
        throw new StudioRequestError("Provide an image file to auto-label.", 400);
      }
      const bytes = Buffer.from(await file.arrayBuffer());
      const checked = validateImageUploadMeta({
        filename: file.name || "slide.png",
        mimeType: file.type,
        sizeBytes: bytes.byteLength,
      });
      if (!checked.ok) throw new StudioRequestError(checked.error, checked.status);
      const hint = typeof form.get("hint") === "string" ? String(form.get("hint")).trim() : undefined;

      const { draft, model } = await autoLabelPodcastAssetImage({
        bytes,
        mimeType: checked.mimeType,
        filename: checked.filename,
        hint,
      });
      return NextResponse.json(
        { ok: true, draft: { ...draft, verified: false }, model },
        { headers: { "Cache-Control": "no-store" } },
      );
    }

    const body = await requestObject(request);
    const hint = typeof body.hint === "string" ? body.hint.trim() : undefined;
    let r2Key = "";
    let filename = "";

    if (typeof body.id === "string" && body.id.trim()) {
      const owned = await findOwnedPodcastVisualAsset(client, userEmail, body.id.trim());
      r2Key = owned.r2_key;
      filename = owned.filename;
    } else if (typeof body.r2_key === "string" && body.r2_key.trim()) {
      const candidateKey = body.r2_key.trim();
      if (!isValidPodcastAssetKey(candidateKey)) {
        throw new StudioRequestError("Provide a valid podcast-assets/ R2 key.", 400);
      }
      const { data: existing } = await client
        .from("podcast_visual_assets")
        .select("owner_email,filename")
        .eq("r2_key", candidateKey)
        .maybeSingle();
      if (existing) {
        assertPodcastAssetOwner(existing as { owner_email?: string | null }, userEmail);
        filename = String((existing as { filename?: string }).filename || "");
      }
      r2Key = candidateKey;
      filename = filename || candidateKey.split("/").pop() || "slide.png";
    } else {
      throw new StudioRequestError("Provide an asset id, r2_key, or image file to auto-label.", 400);
    }

    const { bytes, mimeType } = await readPodcastAssetBytesFromR2(r2Key);
    const { draft, model } = await autoLabelPodcastAssetImage({
      bytes,
      mimeType,
      filename,
      hint,
    });
    return NextResponse.json(
      { ok: true, draft: { ...draft, verified: false }, model },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch (error) {
    return NextResponse.json(errorResponse(error, "podcast_assets_auto_label"), { status: statusFor(error) });
  }
}
