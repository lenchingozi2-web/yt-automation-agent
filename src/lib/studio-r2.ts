import { S3Client, ListObjectsV2Command, PutObjectCommand, DeleteObjectCommand, GetObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import { StudioRequestError } from "./studio-server.ts";

export const R2_CAP = 9_663_676_416;
export const R2_SOFT = 8_053_063_680;
export const R2_TARGET = 8_589_934_592;
const PROTECTED = new Set(["avatars", "audio-library", "podcast-assets"]);
const NOTE_TAG_PREFIX = "__note:";
const UUID_PREFIX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-/i;
const IMAGE_EXT = /\.(?:png|jpe?g|webp|gif)$/i;
const VIDEO_EXT = /\.(?:mp4|mov|webm|m4v|mkv)$/i;
const AUDIO_EXT = /\.(?:mp3|wav|m4a|aac|flac|ogg)$/i;

export type R2MediaType = "image" | "video" | "audio" | "other";

export type R2AssetRow = {
  id?: string;
  file_key: string;
  folder: string;
  display_name: string;
  tags?: string[] | null;
  notes?: string | null;
  size_bytes: number;
  created_at?: string;
  last_used_at?: string | null;
  use_count?: number;
  is_pinned?: boolean;
  status: string;
  eviction_warning_at?: string | null;
};

export type R2Asset = {
  id: string;
  key: string;
  file_key: string;
  filename: string;
  folder: string;
  media_type: R2MediaType;
  label: string;
  display_name: string;
  tags: string[];
  notes: string;
  size_bytes: number;
  created_at: string;
  last_used_at: string | null;
  use_count: number;
  is_pinned: boolean;
  status: string;
  eviction_warning_at: string | null;
};

type RuntimeEnv = Record<string, string | undefined>;

export function inferMediaType(keyOrFilename: string): R2MediaType {
  const clean = keyOrFilename.split("?")[0].trim();
  if (IMAGE_EXT.test(clean)) return "image";
  if (VIDEO_EXT.test(clean)) return "video";
  if (AUDIO_EXT.test(clean)) return "audio";
  return "other";
}

export function extractFilename(fileKey: string): string {
  const base = fileKey.split("/").pop() || fileKey;
  const stripped = base.replace(UUID_PREFIX, "").trim();
  return stripped || base;
}

export function sanitizeLabel(value: unknown, fallbackFilename: string): string {
  const cleaned = typeof value === "string"
    ? value.replace(/[\0-\x1f<>]/g, " ").replace(/\s+/g, " ").trim().slice(0, 120)
    : "";
  return cleaned || fallbackFilename;
}

export function sanitizeNotes(value: unknown): string {
  return typeof value === "string"
    ? value.replace(/[\0-\x1f<>]/g, " ").replace(/\s+/g, " ").trim().slice(0, 300)
    : "";
}

export function normalizeR2Tags(input: unknown): string[] {
  const rawList = Array.isArray(input)
    ? input
    : typeof input === "string"
      ? input.split(/[,;\n]/)
      : [];
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const entry of rawList) {
    if (typeof entry !== "string") continue;
    const trimmed = entry.replace(/[\0-\x1f<>]/g, " ").replace(/\s+/g, " ").trim();
    if (!trimmed || trimmed.startsWith(NOTE_TAG_PREFIX)) continue;
    const compact = trimmed.slice(0, 40);
    const key = compact.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    tags.push(compact);
    if (tags.length >= 20) break;
  }
  return tags;
}

function splitStoredTagsAndNote(rawTags: unknown, rawNotes: unknown): { tags: string[]; notes: string } {
  const list = Array.isArray(rawTags) ? rawTags.filter((item): item is string => typeof item === "string") : [];
  let embeddedNote = "";
  const userTags: string[] = [];
  for (const tag of list) {
    if (tag.startsWith(NOTE_TAG_PREFIX)) {
      if (!embeddedNote) embeddedNote = sanitizeNotes(tag.slice(NOTE_TAG_PREFIX.length));
    } else {
      userTags.push(tag);
    }
  }
  const explicitNotes = sanitizeNotes(rawNotes);
  return { tags: normalizeR2Tags(userTags), notes: explicitNotes || embeddedNote };
}

function packFallbackTags(tags: string[], notes: string): string[] {
  const cleanTags = normalizeR2Tags(tags);
  const cleanNote = sanitizeNotes(notes);
  return cleanNote ? [...cleanTags.slice(0, 19), `${NOTE_TAG_PREFIX}${cleanNote}`] : cleanTags;
}

export function normalizeR2Asset(row: Partial<R2AssetRow> & { file_key: string; size_bytes?: number }): R2Asset {
  const fileKey = row.file_key;
  const filename = extractFilename(fileKey);
  const folder = row.folder || fileKey.split("/")[0] || "";
  const label = sanitizeLabel(row.display_name, filename);
  const { tags, notes } = splitStoredTagsAndNote(row.tags, row.notes);
  return {
    id: row.id || "",
    key: fileKey,
    file_key: fileKey,
    filename,
    folder,
    media_type: inferMediaType(filename || fileKey),
    label,
    display_name: label,
    tags,
    notes,
    size_bytes: Math.max(0, Number(row.size_bytes) || 0),
    created_at: row.created_at || "",
    last_used_at: row.last_used_at ?? null,
    use_count: Math.max(0, Number(row.use_count) || 0),
    is_pinned: row.is_pinned === true,
    status: row.status || "untracked",
    eviction_warning_at: row.eviction_warning_at ?? null,
  };
}

export function filterR2Assets(assets: R2Asset[], query: string, folder?: string): R2Asset[] {
  const needle = query.trim().toLowerCase();
  const terms = needle ? needle.split(/\s+/).filter(Boolean) : [];
  return assets.filter((asset) => {
    if (folder && asset.folder !== folder) return false;
    if (!terms.length) return true;
    const haystack = [asset.label, asset.filename, asset.notes, ...asset.tags].join(" ").toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

function isMissingNotesColumnError(error: unknown): boolean {
  const err = error as { code?: string; message?: string; details?: string } | null;
  const text = `${err?.message || ""} ${err?.details || ""}`;
  return (err?.code === "PGRST204" || err?.code === "42703" || /column .*notes.* does not exist|could not find the 'notes' column|schema cache/i.test(text))
    && /notes/i.test(text);
}

const SELECT_WITH_NOTES = "id,file_key,folder,display_name,tags,notes,size_bytes,created_at,last_used_at,use_count,is_pinned,status,eviction_warning_at";
const SELECT_BASE = "id,file_key,folder,display_name,tags,size_bytes,created_at,last_used_at,use_count,is_pinned,status,eviction_warning_at";

export async function r2Client() {
  const runtime = (globalThis as typeof globalThis & { __LENSIQ_CLOUDFLARE_ENV__?: RuntimeEnv }).__LENSIQ_CLOUDFLARE_ENV__;
  const account = runtime?.CLOUDFLARE_R2_ACCOUNT_ID || process.env.CLOUDFLARE_R2_ACCOUNT_ID;
  const accessKeyId = runtime?.CLOUDFLARE_R2_ACCESS_KEY_ID || process.env.CLOUDFLARE_R2_ACCESS_KEY_ID;
  const secretAccessKey = runtime?.CLOUDFLARE_R2_SECRET_ACCESS_KEY || process.env.CLOUDFLARE_R2_SECRET_ACCESS_KEY;
  const bucket = runtime?.CLOUDFLARE_R2_BUCKET_NAME || process.env.CLOUDFLARE_R2_BUCKET_NAME;
  if (!account || !accessKeyId || !secretAccessKey || !bucket) throw new StudioRequestError("R2 is not configured. Set the Cloudflare R2 account, bucket, and S3 credentials.", 503);
  return { client: new S3Client({ region: "auto", endpoint: `https://${account}.r2.cloudflarestorage.com`, credentials: { accessKeyId, secretAccessKey } }), bucket };
}

export function toR2RequestError(error: unknown, operation: "list" | "read" | "write" | "delete"): StudioRequestError {
  if (error instanceof StudioRequestError) return error;
  const err = error as { name?: string; Code?: string; code?: string; message?: string; $metadata?: { httpStatusCode?: number } } | null;
  const status = err?.$metadata?.httpStatusCode;
  const code = String(err?.Code || err?.code || err?.name || "");
  const message = String(err?.message || "");
  if (status === 403 || /AccessDenied/i.test(code) || /\bAccess\s*Denied\b/i.test(message)) {
    const detail = operation === "write" || operation === "delete"
      ? "Cloudflare R2 returned 403 AccessDenied. Your R2 API token may be Read-Only — update it to Object Read & Write permissions for this bucket."
      : "Cloudflare R2 returned 403 AccessDenied. Verify the R2 API token is valid and has access to this bucket (Object Read & Write recommended).";
    return new StudioRequestError(detail, 403);
  }
  return new StudioRequestError(
    message ? `Cloudflare R2 ${operation} failed: ${message.slice(0, 180)}` : `Cloudflare R2 ${operation} failed.`,
    status && status >= 400 && status < 600 ? status : 502,
  );
}

export async function listObjects(client: S3Client, bucket: string) {
  const all: { key: string; size: number; lastModified?: Date }[] = [];
  let ContinuationToken: string | undefined;
  try {
    do {
      const page = await client.send(new ListObjectsV2Command({ Bucket: bucket, ContinuationToken }));
      for (const item of page.Contents || []) if (item.Key && !item.Key.endsWith("/")) all.push({ key: item.Key, size: item.Size || 0, lastModified: item.LastModified });
      ContinuationToken = page.IsTruncated ? page.NextContinuationToken : undefined;
    } while (ContinuationToken);
  } catch (error) {
    throw toR2RequestError(error, "list");
  }
  return all;
}

async function rows(db: SupabaseClient): Promise<R2Asset[]> {
  let { data, error }: { data: unknown; error: unknown } = await db.from("r2_assets").select(SELECT_WITH_NOTES).limit(5000);
  if (error && isMissingNotesColumnError(error)) {
    ({ data, error } = await db.from("r2_assets").select(SELECT_BASE).limit(5000));
  }
  if (error) throw new StudioRequestError("The R2 asset inventory is unavailable. Apply the supplied r2_assets migration and try again.", 503);
  return ((data || []) as R2AssetRow[]).map((row) => normalizeR2Asset(row));
}

export async function listCustomClipCatalog(db: SupabaseClient): Promise<R2Asset[]> {
  let { data, error }: { data: unknown; error: unknown } = await db.from("r2_assets").select(SELECT_WITH_NOTES).eq("folder", "custom-clips").eq("status", "active").order("created_at", { ascending: true }).limit(5000);
  if (error && isMissingNotesColumnError(error)) {
    ({ data, error } = await db.from("r2_assets").select(SELECT_BASE).eq("folder", "custom-clips").eq("status", "active").order("created_at", { ascending: true }).limit(5000));
  }
  if (error) return [];
  return ((data || []) as R2AssetRow[])
    .map((row) => normalizeR2Asset(row))
    .filter((asset) => asset.media_type === "image" || asset.media_type === "video");
}

async function referencedKeys(db: SupabaseClient) {
  // The production schema stores the canonical payload in scenes; older deployments
  // do not expose a script column, so asking for it makes the entire R2 library fail.
  const active = await db.from("videos").select("id,scenes").in("status", ["pending", "rendering"]).limit(500);
  if (active.error) throw new StudioRequestError("Active render references could not be verified, so R2 assets cannot be changed right now.", 503);
  const found = new Set<string>();
  const pattern = /(?:^|\/)(?:avatars|audio-library|custom-clips|podcasts|renders)\/[^\s"'<>]+/g;
  for (const row of active.data || []) {
    if (row.id) found.add(`renders/${row.id}.mp4`);
    const text = JSON.stringify(row.scenes);
    for (const match of text.match(pattern) || []) found.add(match.replace(/^\//, ""));
  }
  return found;
}

async function removeAsset(client: S3Client, bucket: string, db: SupabaseClient, asset: R2Asset) {
  try {
    await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: asset.file_key }));
  } catch (error) {
    throw toR2RequestError(error, "delete");
  }
  const result = await db.from("r2_assets").delete().eq("id", asset.id);
  if (result.error) throw result.error;
}

export async function inventory(db: SupabaseClient, options?: { folder?: string; query?: string }) {
  const { client, bucket } = await r2Client();
  const [objects, assets] = await Promise.all([listObjects(client, bucket), rows(db)]);
  const byKey = new Map(assets.map((asset) => [asset.file_key, asset]));
  const tracked = objects.reduce((sum, object) => sum + object.size, 0);
  const candidates = assets.filter((asset) => asset.folder === "custom-clips" && !asset.is_pinned && !asset.eviction_warning_at && asset.status === "active");
  if (tracked >= R2_SOFT && candidates.length) {
    const ids = candidates.map((asset) => asset.id);
    const warningAt = new Date().toISOString();
    await db.from("r2_assets").update({ eviction_warning_at: warningAt }).in("id", ids);
    for (const asset of candidates) byKey.set(asset.file_key, { ...asset, eviction_warning_at: warningAt });
  } else if (tracked < R2_SOFT) {
    const staleWarnings = assets.filter((asset) => asset.folder === "custom-clips" && asset.eviction_warning_at && asset.status === "active");
    if (staleWarnings.length) await db.from("r2_assets").update({ eviction_warning_at: null }).in("id", staleWarnings.map((asset) => asset.id));
  }
  const normalized = objects.map((object) => {
    const existing = byKey.get(object.key);
    return normalizeR2Asset({
      ...(existing || {}),
      file_key: object.key,
      size_bytes: object.size,
      folder: existing?.folder || object.key.split("/")[0] || "",
      display_name: existing?.display_name || extractFilename(object.key),
      status: existing?.status || "untracked",
    });
  });
  const filtered = options?.folder || options?.query
    ? filterR2Assets(normalized, options.query || "", options.folder || undefined)
    : normalized;
  return { ok: true, used_bytes: tracked, cap_bytes: R2_CAP, soft_threshold_bytes: R2_SOFT, assets: filtered };
}

export async function readAssetPreview(fileKey: string): Promise<{ bytes: Uint8Array; contentType: string }> {
  if (!/^(?:custom-clips|avatars)\/[A-Za-z0-9._/-]{1,240}$/.test(fileKey) || fileKey.includes("//") || fileKey.split("/").includes("..")) {
    throw new StudioRequestError("Invalid asset preview key.", 400);
  }
  if (inferMediaType(fileKey) !== "image") {
    throw new StudioRequestError("Inline preview is only available for image assets.", 415);
  }
  const { client, bucket } = await r2Client();
  let response;
  try {
    response = await client.send(new GetObjectCommand({ Bucket: bucket, Key: fileKey }));
  } catch (error) {
    throw toR2RequestError(error, "read");
  }
  if ((response.ContentLength || 0) > 8 * 1024 * 1024) {
    throw new StudioRequestError("Preview image exceeds size limit.", 413);
  }
  if (!response.Body) throw new StudioRequestError("Asset preview not found.", 404);
  const bytes = await response.Body.transformToByteArray();
  const ext = fileKey.split(".").pop()?.toLowerCase();
  const contentType = response.ContentType || (ext === "png" ? "image/png" : ext === "webp" ? "image/webp" : "image/jpeg");
  return { bytes, contentType };
}

export async function uploadAsset(
  db: SupabaseClient,
  folder: string,
  originalFilename: string,
  mime: string,
  bytes: Buffer,
  tags: string[],
  options?: { label?: string; notes?: string },
): Promise<R2Asset> {
  if (!["avatars", "audio-library", "custom-clips", "podcasts"].includes(folder)) throw new StudioRequestError("Choose avatars, audio-library, custom-clips, or podcasts.", 400);
  if (!bytes.length || bytes.length > 300 * 1024 * 1024) throw new StudioRequestError("Upload must be between 1 byte and 300 MiB.", 413);
  const type = mime.toLowerCase().split(";")[0];
  const validType = folder === "audio-library" || folder === "podcasts" ? type.startsWith("audio/") || ["audio/mpeg", "audio/wav", "audio/mp4", "application/ogg"].includes(type)
    : folder === "avatars" ? type.startsWith("image/") || type.startsWith("video/")
    : type.startsWith("image/") || type.startsWith("video/");
  if (!validType) throw new StudioRequestError("This folder accepts only its matching image, video, or audio media type.", 415);
  const { client, bucket } = await r2Client();
  const [objects, assets, refs] = await Promise.all([listObjects(client, bucket), rows(db), referencedKeys(db)]);
  let used = objects.reduce((sum, object) => sum + object.size, 0);
  if (used + bytes.length > R2_CAP) {
    const objectByKey = new Map(objects.map((o) => [o.key, o]));
    const active = new Set(assets.filter((a) => refs.has(a.file_key)).map((a) => a.file_key));
    const eligible = assets.filter((a) => !PROTECTED.has(a.folder) && !a.is_pinned && !active.has(a.file_key) && objectByKey.has(a.file_key));
    const sortOld = (a: R2Asset, b: R2Asset) => (Date.parse(a.last_used_at || a.created_at) || 0) - (Date.parse(b.last_used_at || b.created_at) || 0) || a.use_count - b.use_count;
    const warningCutoff = Date.now() - 48 * 60 * 60 * 1000;
    const completed = await db.from("videos").select("id,scenes,status").eq("status", "completed").limit(500);
    const completedKeys = new Set<string>();
    for (const video of completed.data || []) {
      if (video.id) completedKeys.add(`renders/${video.id}.mp4`);
      for (const match of JSON.stringify(video.scenes).match(/renders\/[^\s"'<>]+/g) || []) completedKeys.add(match);
    }
    const renderIds = new Set(eligible.filter((a) => a.folder === "renders" && completedKeys.has(a.file_key)).map((a) => a.id));
    const expiredWarning = new Set(eligible.filter((a) => a.folder === "custom-clips" && a.eviction_warning_at && Date.parse(a.eviction_warning_at) < warningCutoff).map((a) => a.id));
    const ordered = [...eligible.filter((a) => renderIds.has(a.id)).sort((a,b) => Date.parse(a.created_at)-Date.parse(b.created_at)),
      ...eligible.filter((a) => expiredWarning.has(a.id)).sort(sortOld),
      ...eligible.filter((a) => a.folder === "custom-clips" && !expiredWarning.has(a.id)).sort(sortOld)];
    const deleted = new Set<string>();
    for (const asset of ordered) {
      if (used + bytes.length <= R2_TARGET) break;
      await removeAsset(client, bucket, db, asset);
      used -= objectByKey.get(asset.file_key)?.size || asset.size_bytes;
      deleted.add(asset.id);
    }
    if (used + bytes.length > R2_CAP) throw new StudioRequestError("R2 storage is at the 9.0 GB limit. Protected or active files prevent cleanup; remove or pin nothing further and retry after freeing space.", 413);
    if (used + bytes.length > R2_TARGET && deleted.size) { /* cap satisfied; target is a cleanup goal where eligible bytes permit it */ }
  }
  const safeFilename = originalFilename.replace(/[\\/\0-\x1f]/g, "-").slice(0, 120) || "asset";
  const label = sanitizeLabel(options?.label, safeFilename);
  const cleanTags = normalizeR2Tags(tags);
  const cleanNotes = sanitizeNotes(options?.notes);
  const key = `${folder}/${crypto.randomUUID()}-${safeFilename}`;
  try {
    await client.send(new PutObjectCommand({ Bucket: bucket, Key: key, Body: bytes, ContentLength: bytes.length, ContentType: mime || "application/octet-stream" }));
  } catch (error) {
    throw toR2RequestError(error, "write");
  }
  let { data, error }: { data: unknown; error: unknown } = await db.from("r2_assets").insert({
    file_key: key, folder, display_name: label, tags: cleanTags, notes: cleanNotes,
    size_bytes: bytes.length, status: "active", use_count: 0, is_pinned: PROTECTED.has(folder),
  }).select(SELECT_WITH_NOTES).single();
  if (error && isMissingNotesColumnError(error)) {
    ({ data, error } = await db.from("r2_assets").insert({
      file_key: key, folder, display_name: label, tags: packFallbackTags(cleanTags, cleanNotes),
      size_bytes: bytes.length, status: "active", use_count: 0, is_pinned: PROTECTED.has(folder),
    }).select(SELECT_BASE).single());
  }
  if (error) {
    try {
      await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: key }));
    } catch { /* best-effort rollback */ }
    throw error;
  }
  return normalizeR2Asset(data as R2AssetRow);
}

export async function updateAssetMetadata(
  db: SupabaseClient,
  target: { id?: string; key?: string; file_key?: string; size_bytes?: number },
  patch: { label?: unknown; tags?: unknown; notes?: unknown },
): Promise<{ ok: true; asset: R2Asset; message: string }> {
  const assets = await rows(db);
  const lookupKey = typeof target.key === "string" && target.key.trim()
    ? target.key.trim()
    : typeof target.file_key === "string" && target.file_key.trim()
      ? target.file_key.trim()
      : "";
  const existing = assets.find((item) => (target.id && item.id === target.id) || (lookupKey && item.file_key === lookupKey));

  if (!existing) {
    if (!lookupKey || !/^(?:avatars|audio-library|custom-clips|podcasts)\/[A-Za-z0-9._/-]{1,240}$/.test(lookupKey) || lookupKey.includes("//") || lookupKey.split("/").includes("..")) {
      throw new StudioRequestError("That R2 asset was not found.", 404);
    }
    const folder = lookupKey.split("/")[0] || "";
    const filename = extractFilename(lookupKey);
    const label = sanitizeLabel(patch.label, filename);
    const cleanTags = normalizeR2Tags(patch.tags);
    const cleanNotes = sanitizeNotes(patch.notes);
    let { data, error }: { data: unknown; error: unknown } = await db.from("r2_assets").upsert({
      file_key: lookupKey, folder, display_name: label, tags: cleanTags, notes: cleanNotes,
      size_bytes: Math.max(0, Number(target.size_bytes) || 0), status: "active", use_count: 0, is_pinned: PROTECTED.has(folder),
    }, { onConflict: "file_key" }).select(SELECT_WITH_NOTES).single();
    if (error && isMissingNotesColumnError(error)) {
      ({ data, error } = await db.from("r2_assets").upsert({
        file_key: lookupKey, folder, display_name: label, tags: packFallbackTags(cleanTags, cleanNotes),
        size_bytes: Math.max(0, Number(target.size_bytes) || 0), status: "active", use_count: 0, is_pinned: PROTECTED.has(folder),
      }, { onConflict: "file_key" }).select(SELECT_BASE).single());
    }
    if (error) throw error;
    return { ok: true, asset: normalizeR2Asset(data as R2AssetRow), message: "Asset metadata saved." };
  }

  const label = patch.label !== undefined ? sanitizeLabel(patch.label, existing.filename) : existing.label;
  const cleanTags = patch.tags !== undefined ? normalizeR2Tags(patch.tags) : existing.tags;
  const cleanNotes = patch.notes !== undefined ? sanitizeNotes(patch.notes) : existing.notes;
  let { data, error }: { data: unknown; error: unknown } = await db.from("r2_assets").update({
    display_name: label,
    tags: cleanTags,
    notes: cleanNotes,
  }).eq("id", existing.id).select(SELECT_WITH_NOTES).single();
  if (error && isMissingNotesColumnError(error)) {
    ({ data, error } = await db.from("r2_assets").update({
      display_name: label,
      tags: packFallbackTags(cleanTags, cleanNotes),
    }).eq("id", existing.id).select(SELECT_BASE).single());
  }
  if (error) throw error;
  return { ok: true, asset: normalizeR2Asset(data as R2AssetRow), message: "Asset metadata saved." };
}

export async function mutateAsset(
  db: SupabaseClient,
  action: string,
  id: string,
  pinned?: boolean,
  metadata?: { key?: string; file_key?: string; size_bytes?: number; label?: unknown; tags?: unknown; notes?: unknown },
) {
  if (action === "update_metadata") {
    return updateAssetMetadata(db, { id, key: metadata?.key, file_key: metadata?.file_key, size_bytes: metadata?.size_bytes }, {
      label: metadata?.label, tags: metadata?.tags, notes: metadata?.notes,
    });
  }
  const assets = await rows(db);
  const asset = assets.find((item) => item.id === id);
  if (!asset) throw new StudioRequestError("That R2 asset was not found.", 404);
  if (action === "pin") {
    if (asset.folder !== "custom-clips") throw new StudioRequestError("Only custom-clips can be manually pinned. Avatar/audio assets are Tier 0 protected; podcasts are ephemeral and renders expire after seven days.", 409);
    const result = await db.from("r2_assets").update({ is_pinned: !!pinned, eviction_warning_at: pinned ? null : asset.eviction_warning_at }).eq("id", id);
    if (result.error) throw result.error;
    return { ok: true, message: pinned ? "Asset pinned; it will not be auto-deleted." : "Asset unpinned." };
  }
  if (action === "delete") {
    if (PROTECTED.has(asset.folder) || asset.is_pinned) throw new StudioRequestError("Protected or pinned assets cannot be deleted until unpinned; Tier 0 folders are always protected.", 409);
    const refs = await referencedKeys(db);
    if (refs.has(asset.file_key)) throw new StudioRequestError("This asset is referenced by a pending or rendering job.", 409);
    const { client, bucket } = await r2Client();
    await removeAsset(client, bucket, db, asset);
    return { ok: true, message: "Asset deleted from R2 and its inventory record removed." };
  }
  throw new StudioRequestError("Unsupported asset action.", 400);
}
