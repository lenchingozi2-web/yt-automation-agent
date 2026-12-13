import { S3Client, ListObjectsV2Command, PutObjectCommand, DeleteObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import { StudioRequestError } from "@/src/lib/studio-server";

export const R2_CAP = 9_663_676_416;
export const R2_SOFT = 8_053_063_680;
export const R2_TARGET = 8_589_934_592;
const PROTECTED = new Set(["avatars", "audio-library"]);
export type R2Asset = { id: string; file_key: string; folder: string; display_name: string; tags: string[]; size_bytes: number; created_at: string; last_used_at: string | null; use_count: number; is_pinned: boolean; status: string; eviction_warning_at: string | null };

type RuntimeEnv = Record<string, string | undefined>;
let cloudflareEnvPromise: Promise<RuntimeEnv | null> | undefined;

async function cloudflareEnv() {
  cloudflareEnvPromise ??= import("cloudflare:workers").then(({ env }) => env as RuntimeEnv).catch(() => null);
  return cloudflareEnvPromise;
}

export async function r2Client() {
  const runtime = await cloudflareEnv();
  const account = runtime?.CLOUDFLARE_R2_ACCOUNT_ID || process.env.CLOUDFLARE_R2_ACCOUNT_ID;
  const accessKeyId = runtime?.CLOUDFLARE_R2_ACCESS_KEY_ID || process.env.CLOUDFLARE_R2_ACCESS_KEY_ID;
  const secretAccessKey = runtime?.CLOUDFLARE_R2_SECRET_ACCESS_KEY || process.env.CLOUDFLARE_R2_SECRET_ACCESS_KEY;
  const bucket = runtime?.CLOUDFLARE_R2_BUCKET_NAME || process.env.CLOUDFLARE_R2_BUCKET_NAME;
  if (!account || !accessKeyId || !secretAccessKey || !bucket) throw new StudioRequestError("R2 is not configured. Set the Cloudflare R2 account, bucket, and S3 credentials.", 503);
  return { client: new S3Client({ region: "auto", endpoint: `https://${account}.r2.cloudflarestorage.com`, credentials: { accessKeyId, secretAccessKey } }), bucket };
}

export async function listObjects(client: S3Client, bucket: string) {
  const all: { key: string; size: number; lastModified?: Date }[] = [];
  let ContinuationToken: string | undefined;
  do {
    const page = await client.send(new ListObjectsV2Command({ Bucket: bucket, ContinuationToken }));
    for (const item of page.Contents || []) if (item.Key && !item.Key.endsWith("/")) all.push({ key: item.Key, size: item.Size || 0, lastModified: item.LastModified });
    ContinuationToken = page.IsTruncated ? page.NextContinuationToken : undefined;
  } while (ContinuationToken);
  return all;
}

async function rows(db: SupabaseClient) {
  const result = await db.from("r2_assets").select("id,file_key,folder,display_name,tags,size_bytes,created_at,last_used_at,use_count,is_pinned,status,eviction_warning_at").limit(5000);
  if (result.error) throw new StudioRequestError("The R2 asset inventory is unavailable. Apply the supplied r2_assets migration and try again.", 503);
  return (result.data || []) as R2Asset[];
}

async function referencedKeys(db: SupabaseClient) {
  const active = await db.from("videos").select("id,scenes,script").in("status", ["pending", "rendering"]).limit(500);
  if (active.error) throw new StudioRequestError("Active render references could not be verified, so R2 assets cannot be changed right now.", 503);
  const found = new Set<string>();
  const pattern = /(?:^|\/)(?:avatars|audio-library|custom-clips|podcasts|renders)\/[^\s"'<>]+/g;
  for (const row of active.data || []) {
    if (row.id) found.add(`renders/${row.id}.mp4`);
    const text = JSON.stringify([row.scenes, row.script]);
    for (const match of text.match(pattern) || []) found.add(match.replace(/^\//, ""));
  }
  return found;
}

async function removeAsset(client: S3Client, bucket: string, db: SupabaseClient, asset: R2Asset) {
  await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: asset.file_key }));
  const result = await db.from("r2_assets").delete().eq("id", asset.id);
  if (result.error) throw result.error;
}

export async function inventory(db: SupabaseClient) {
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
  return { ok: true, used_bytes: tracked, cap_bytes: R2_CAP, soft_threshold_bytes: R2_SOFT,
    assets: objects.map((object) => ({ ...byKey.get(object.key), file_key: object.key, size_bytes: object.size, folder: object.key.split("/")[0] || "", display_name: byKey.get(object.key)?.display_name || object.key.split("/").pop() || object.key, status: byKey.get(object.key)?.status || "untracked" })) };
}

export async function uploadAsset(db: SupabaseClient, folder: string, displayName: string, mime: string, bytes: Buffer, tags: string[]) {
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
  const safe = displayName.replace(/[\\/\0-\x1f]/g, "-").slice(0, 120) || "asset";
  const key = `${folder}/${crypto.randomUUID()}-${safe}`;
  await client.send(new PutObjectCommand({ Bucket: bucket, Key: key, Body: bytes, ContentLength: bytes.length, ContentType: mime || "application/octet-stream" }));
  const result = await db.from("r2_assets").insert({ file_key: key, folder, display_name: safe, tags: tags.slice(0, 20), size_bytes: bytes.length, status: "active", use_count: 0, is_pinned: PROTECTED.has(folder) }).select("id,file_key,folder,display_name,tags,size_bytes,created_at,last_used_at,use_count,is_pinned,status,eviction_warning_at").single();
  if (result.error) { await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: key })); throw result.error; }
  return result.data as R2Asset;
}

export async function mutateAsset(db: SupabaseClient, action: string, id: string, pinned?: boolean) {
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
