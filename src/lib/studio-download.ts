import { GetObjectCommand, HeadObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import { normalizeVideo } from "./studio.ts";
import { runtimeEnv } from "./studio-env.ts";
import { r2Client } from "./studio-r2.ts";
import { findVideo, jobIdOf, StudioRequestError } from "./studio-server.ts";

export type DownloadVariant = "review" | "master";

export function safeDownloadFilename(title: unknown, variant: DownloadVariant = "review"): string {
  const raw = typeof title === "string" ? title : "";
  const normalized = raw
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-zA-Z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .toLowerCase()
    .slice(0, 72)
    .replace(/-+$/g, "");
  const base = normalized || "lenxiq-studio-video";
  const suffix = variant === "master" ? "-master" : "";
  return `${base}${suffix}.mp4`;
}

export function attachmentContentDisposition(filename: string): string {
  const clean = filename.replace(/["\\\r\n]/g, "") || "lenxiq-studio-video.mp4";
  const encoded = encodeURIComponent(clean).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());
  return `attachment; filename="${clean}"; filename*=UTF-8''${encoded}`;
}

export function downloadHeaders(filename: string, extra?: Record<string, string>): Record<string, string> {
  return {
    "Content-Type": "video/mp4",
    "Content-Disposition": attachmentContentDisposition(filename),
    "Cache-Control": "private, no-store, max-age=0",
    "X-Content-Type-Options": "nosniff",
    ...(extra || {}),
  };
}

function rfc3986Encode(value: string): string {
  return encodeURIComponent(value).replace(/[!'()*]/g, (char) => "%" + char.charCodeAt(0).toString(16).toUpperCase());
}

function toHex(bytes: ArrayBuffer | Uint8Array): string {
  const view = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  return Array.from(view, (b) => b.toString(16).padStart(2, "0")).join("");
}

async function sha256Hex(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return toHex(digest);
}

async function hmacSha256(key: ArrayBuffer | Uint8Array | string, data: string): Promise<Uint8Array> {
  const rawKey = typeof key === "string"
    ? new TextEncoder().encode(key)
    : key instanceof Uint8Array ? key : new Uint8Array(key);
  const keyBuf = new ArrayBuffer(rawKey.byteLength);
  new Uint8Array(keyBuf).set(rawKey);
  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    keyBuf,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = await crypto.subtle.sign("HMAC", cryptoKey, new TextEncoder().encode(data));
  return new Uint8Array(sig);
}

/**
 * Generate a standard AWS SigV4 presigned GET URL for Cloudflare R2 using Web Crypto,
 * forcing Content-Disposition: attachment and Content-Type: video/mp4 so mobile browsers
 * (iOS Safari and Android Chrome) save the MP4 directly instead of opening a streaming tab.
 */
export async function presignR2AttachmentUrl(params: {
  accountId: string;
  accessKeyId: string;
  secretAccessKey: string;
  bucket: string;
  key: string;
  filename: string;
  expiresSeconds?: number;
  now?: Date;
}): Promise<string> {
  const expires = Math.max(60, Math.min(3600, Math.round(params.expiresSeconds ?? 300)));
  const now = params.now ?? new Date();
  const amzDate = now.toISOString().replace(/[:-]|\.\d{3}/g, "");
  const dateStamp = amzDate.slice(0, 8);
  const region = "auto";
  const service = "s3";
  const host = `${params.accountId}.r2.cloudflarestorage.com`;
  const credentialScope = `${dateStamp}/${region}/${service}/aws4_request`;
  const canonicalUri = "/" + [params.bucket, ...params.key.split("/")].map(rfc3986Encode).join("/");

  const queryEntries: [string, string][] = [
    ["X-Amz-Algorithm", "AWS4-HMAC-SHA256"],
    ["X-Amz-Credential", `${params.accessKeyId}/${credentialScope}`],
    ["X-Amz-Date", amzDate],
    ["X-Amz-Expires", String(expires)],
    ["X-Amz-SignedHeaders", "host"],
    ["response-content-disposition", attachmentContentDisposition(params.filename)],
    ["response-content-type", "video/mp4"],
  ];
  queryEntries.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  const canonicalQuery = queryEntries.map(([k, v]) => `${rfc3986Encode(k)}=${rfc3986Encode(v)}`).join("&");
  const canonicalHeaders = `host:${host}\n`;
  const canonicalRequest = ["GET", canonicalUri, canonicalQuery, canonicalHeaders, "host", "UNSIGNED-PAYLOAD"].join("\n");
  const stringToSign = ["AWS4-HMAC-SHA256", amzDate, credentialScope, await sha256Hex(canonicalRequest)].join("\n");

  const kDate = await hmacSha256("AWS4" + params.secretAccessKey, dateStamp);
  const kRegion = await hmacSha256(kDate, region);
  const kService = await hmacSha256(kRegion, service);
  const kSigning = await hmacSha256(kService, "aws4_request");
  const signature = toHex(await hmacSha256(kSigning, stringToSign));

  return `https://${host}${canonicalUri}?${canonicalQuery}&X-Amz-Signature=${signature}`;
}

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
