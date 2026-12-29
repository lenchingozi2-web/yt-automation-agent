import { GetObjectCommand, HeadObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import { normalizeVideo } from "./studio.ts";
import {
  attachmentContentDisposition,
  downloadHeaders,
  presignR2AttachmentUrl,
  safeDownloadFilename,
  type DownloadVariant,
} from "./studio-download-core.ts";
import { runtimeEnv } from "./studio-env.ts";
import { r2Client } from "./studio-r2.ts";
import { findVideo, jobIdOf, StudioRequestError } from "./studio-server.ts";

export {
  attachmentContentDisposition,
  downloadHeaders,
  presignR2AttachmentUrl,
  safeDownloadFilename,
  type DownloadVariant,
};

function r2EnvConfig() {
  const accountId = runtimeEnv("CLOUDFLARE_R2_ACCOUNT_ID").trim();
  const accessKeyId = runtimeEnv("CLOUDFLARE_R2_ACCESS_KEY_ID").trim();
  const secretAccessKey = runtimeEnv("CLOUDFLARE_R2_SECRET_ACCESS_KEY").trim();
  const bucket = runtimeEnv("CLOUDFLARE_R2_BUCKET_NAME").trim();
  if (!accountId || !accessKeyId || !secretAccessKey || !bucket) return null;
  return { accountId, accessKeyId, secretAccessKey, bucket };
}

function previewObjectName(videoId: string, videoUrl?: string): string {
  if (videoUrl) {
    try {
      const path = new URL(videoUrl).pathname;
      const tail = path.split("/").pop();
      if (tail && /^[0-9a-f-]+(?:-pace-v1)?\.mp4$/i.test(tail)) return tail;
    } catch {
      // Fallback to default videoId.mp4
    }
  }
  return `${videoId}.mp4`;
}

export type ResolvedDownload = {
  filename: string;
  variant: DownloadVariant;
  source: "r2" | "supabase";
  downloadUrl: string;
  sizeBytes?: number;
};

async function headR2Object(key: string): Promise<{ exists: boolean; sizeBytes?: number }> {
  try {
    const { client, bucket } = await r2Client();
    const head = await client.send(new HeadObjectCommand({ Bucket: bucket, Key: key }));
    return { exists: true, sizeBytes: Number(head.ContentLength || 0) || undefined };
  } catch {
    return { exists: false };
  }
}

export async function resolveVideoDownload(
  client: SupabaseClient,
  videoId: string,
  requestedVariant: DownloadVariant = "review",
  userId?: string,
): Promise<ResolvedDownload> {
  const id = jobIdOf(videoId);
  if (!id) throw new StudioRequestError("Choose a valid video to download.", 400);
  const row = await findVideo(client, id);
  if (!row || (userId && row.user_id && row.user_id !== userId)) {
    throw new StudioRequestError("That video was not found.", 404);
  }
  if (row.status !== "completed") {
    throw new StudioRequestError("This video is not finished rendering yet.", 409);
  }
  const video = normalizeVideo(row);
  const r2Key = `renders/${id}.mp4`;
  const r2Conf = r2EnvConfig();

  const tryR2 = async (variantLabel: DownloadVariant): Promise<ResolvedDownload | null> => {
    if (!r2Conf) return null;
    const probe = await headR2Object(r2Key);
    if (!probe.exists) return null;
    const downloadUrl = await presignR2AttachmentUrl({
      ...r2Conf,
      key: r2Key,
      filename: safeDownloadFilename(video.title, variantLabel),
      expiresSeconds: 300,
    });
    return { filename: safeDownloadFilename(video.title, variantLabel), variant: variantLabel, source: "r2", downloadUrl, sizeBytes: probe.sizeBytes };
  };

  const trySupabasePreview = async (variantLabel: DownloadVariant): Promise<ResolvedDownload | null> => {
    if (!video.video_url || video.preview_expired_at) return null;
    const bucket = runtimeEnv("SUPABASE_VIDEO_BUCKET") || "renders";
    const objectName = previewObjectName(id, video.video_url);
    const { data, error } = await client.storage.from(bucket).createSignedUrl(objectName, 300, {
      download: safeDownloadFilename(video.title, variantLabel),
    });
    if (error || !data?.signedUrl) return null;
    return { filename: safeDownloadFilename(video.title, variantLabel), variant: variantLabel, source: "supabase", downloadUrl: data.signedUrl };
  };

  if (requestedVariant === "master") {
    const r2Master = await tryR2("master");
    if (r2Master) return r2Master;
    if (!video.has_full_quality_master) {
      const sameAsReview = await trySupabasePreview("master");
      if (sameAsReview) return sameAsReview;
    }
    throw new StudioRequestError("The full-quality master file is no longer available in R2 storage (it may have expired or been cleaned up after upload).", 410);
  }

  // Review Copy requested: prefer Supabase review copy, fall back to R2 render mirror if preview expired.
  const reviewSigned = await trySupabasePreview("review");
  if (reviewSigned) return reviewSigned;
  const r2Fallback = await tryR2("review");
  if (r2Fallback) return r2Fallback;
  throw new StudioRequestError("This video file is missing or has expired from storage.", 410);
}

export async function resolveR2RenderKeyDownload(fileKey: string, title?: string): Promise<ResolvedDownload> {
  if (!/^renders\/[A-Za-z0-9._-]{1,200}\.mp4$/i.test(fileKey) || fileKey.includes("..") || fileKey.includes("//")) {
    throw new StudioRequestError("Invalid render file key.", 400);
  }
  const r2Conf = r2EnvConfig();
  if (!r2Conf) throw new StudioRequestError("Cloudflare R2 storage is not configured.", 503);
  const probe = await headR2Object(fileKey);
  if (!probe.exists) throw new StudioRequestError("That render file is missing or expired from R2 storage.", 404);
  const filename = safeDownloadFilename(title || fileKey.replace(/^renders\//, "").replace(/\.mp4$/i, ""), "master");
  const downloadUrl = await presignR2AttachmentUrl({
    ...r2Conf,
    key: fileKey,
    filename,
    expiresSeconds: 300,
  });
  return { filename, variant: "master", source: "r2", downloadUrl, sizeBytes: probe.sizeBytes };
}

export async function streamR2RenderObject(fileKey: string): Promise<{ body: ReadableStream<Uint8Array> | Uint8Array; contentLength?: number }> {
  const { client, bucket } = await r2Client();
  const obj = await client.send(new GetObjectCommand({ Bucket: bucket, Key: fileKey }));
  if (!obj.Body) throw new StudioRequestError("Rendered video object not found in R2.", 404);
  const webStream = typeof obj.Body.transformToWebStream === "function"
    ? obj.Body.transformToWebStream() as ReadableStream<Uint8Array>
    : await obj.Body.transformToByteArray();
  return { body: webStream, contentLength: obj.ContentLength };
}
