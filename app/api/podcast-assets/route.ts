import { NextResponse } from "next/server";
import { PODCAST_ASSET_MAX_BYTES, normalizeTagList } from "@/src/lib/podcast-assets";
import {
  listPodcastVisualAssets,
  registerExistingPodcastVisualAsset,
  uploadPodcastVisualAsset,
} from "@/src/lib/podcast-assets-server";
import { errorResponse, requestObject, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function parseFormTags(raw: FormDataEntryValue | null): string[] | undefined {
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return [];
  if (trimmed.startsWith("[")) {
    try {
      return normalizeTagList(JSON.parse(trimmed) as unknown);
    } catch {
      return normalizeTagList(trimmed);
    }
  }
  return normalizeTagList(trimmed);
}

export async function GET(request: Request) {
  try {
    const { client, userEmail } = await studioContext(request);
    const url = new URL(request.url);
    const query = url.searchParams.get("query") || url.searchParams.get("q") || undefined;
    const category = url.searchParams.get("category") || undefined;
    const organSystem = url.searchParams.get("organ_system") || undefined;
    const verifiedParam = (url.searchParams.get("verified") || "").trim().toLowerCase();
    const verified =
      verifiedParam === "true" || verifiedParam === "verified"
        ? true
        : verifiedParam === "false" || verifiedParam === "unverified"
          ? false
          : undefined;

    const result = await listPodcastVisualAssets(client, userEmail, {
      query,
      category,
      organSystem,
      verified,
    });
    return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "podcast_assets_list"), { status: statusFor(error) });
  }
}

export async function POST(request: Request) {
  try {
    const { client, userEmail } = await studioContext(request);
    const contentType = request.headers.get("content-type") || "";

    if (contentType.includes("multipart/form-data")) {
      const contentLength = Number(request.headers.get("content-length") || 0);
      if (contentLength > PODCAST_ASSET_MAX_BYTES + 2 * 1024 * 1024) {
        throw new StudioRequestError("Upload request exceeds the 12 MiB Podcast Asset limit.", 413);
      }
      const form = await request.formData();
      const file = form.get("file");
      if (!(file instanceof File)) {
        throw new StudioRequestError("Choose an image file (PNG, JPG, or WebP) to upload.", 400);
      }
      const metadata: Record<string, unknown> = {};
      const strField = (key: string) => {
        const value = form.get(key);
        return typeof value === "string" ? value.trim() : "";
      };
      if (strField("title")) metadata.title = strField("title");
      if (strField("category")) metadata.category = strField("category");
      if (strField("organ_system")) metadata.organ_system = strField("organ_system");
      if (strField("stain_or_modality")) metadata.stain_or_modality = strField("stain_or_modality");
      if (strField("caption_label")) metadata.caption_label = strField("caption_label");
      if (strField("exam_notes")) metadata.exam_notes = strField("exam_notes");
      if (strField("copyright_status")) metadata.copyright_status = strField("copyright_status");
      const primary = parseFormTags(form.get("primary_concepts"));
      if (primary !== undefined) metadata.primary_concepts = primary;
      const synonyms = parseFormTags(form.get("synonyms"));
      if (synonyms !== undefined) metadata.synonyms = synonyms;
      const structures = parseFormTags(form.get("visible_structures"));
      if (structures !== undefined) metadata.visible_structures = structures;
      const negatives = parseFormTags(form.get("negative_tags"));
      if (negatives !== undefined) metadata.negative_tags = negatives;
      // Uploads always start unverified until explicitly reviewed by the user.
      metadata.verified = false;

      const bytes = Buffer.from(await file.arrayBuffer());
      const filename = strField("filename") || file.name || "slide.png";
      const result = await uploadPodcastVisualAsset(client, userEmail, {
        filename,
        mimeType: file.type,
        bytes,
        metadata,
      });
      return NextResponse.json(result, { status: 201, headers: { "Cache-Control": "no-store" } });
    }

    const body = await requestObject(request);
    const result = await registerExistingPodcastVisualAsset(client, userEmail, body);
    return NextResponse.json(result, {
      status: result.alreadyRegistered ? 200 : 201,
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "podcast_assets_create"), { status: statusFor(error) });
  }
}
