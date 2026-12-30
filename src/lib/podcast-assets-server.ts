import { DeleteObjectCommand, GetObjectCommand, HeadObjectCommand, PutObjectCommand } from "@aws-sdk/client-s3";
import type { SupabaseClient } from "@supabase/supabase-js";
import {
  PODCAST_ASSET_MAX_BYTES,
  PODCAST_ASSET_R2_PREFIX,
  extractImageDimensions,
  filterPodcastAssetsForVault,
  isValidPodcastAssetKey,
  mimeTypeForPodcastAsset,
  normalizePodcastVisualAsset,
  parseAutoLabelResponse,
  safePodcastAssetFilename,
  sanitizeAssetText,
  validateImageUploadMeta,
  validatePodcastAssetCreate,
  validatePodcastAssetPatch,
  type PodcastAssetAutoLabelDraft,
  type PodcastVisualAsset,
  type PodcastVisualAssetRow,
} from "./podcast-assets.ts";
import { presignR2GetUrl } from "./studio-download-core.ts";
import { readUpstreamErrorDetail, runtimeEnv } from "./studio-env.ts";
import { r2Client } from "./studio-r2.ts";
import { jobIdOf, StudioRequestError } from "./studio-server.ts";

const TABLE = "podcast_visual_assets";
const GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models/";

const SELECT_COLUMNS = [
  "id",
  "owner_email",
  "r2_key",
  "filename",
  "mime_type",
  "width",
  "height",
  "title",
  "category",
  "organ_system",
  "stain_or_modality",
  "primary_concepts",
  "synonyms",
  "visible_structures",
  "negative_tags",
  "caption_label",
  "exam_notes",
  "copyright_status",
  "verified",
  "usage_count",
  "created_at",
  "updated_at",
].join(",");

type GeminiPart = { text?: string; thought?: boolean };
type GeminiReply = { candidates?: { content?: { parts?: GeminiPart[] } }[] };

function r2EnvConfig() {
  const accountId = runtimeEnv("CLOUDFLARE_R2_ACCOUNT_ID").trim();
  const accessKeyId = runtimeEnv("CLOUDFLARE_R2_ACCESS_KEY_ID").trim();
  const secretAccessKey = runtimeEnv("CLOUDFLARE_R2_SECRET_ACCESS_KEY").trim();
  const bucket = runtimeEnv("CLOUDFLARE_R2_BUCKET_NAME").trim();
  if (!accountId || !accessKeyId || !secretAccessKey || !bucket) return null;
  return { accountId, accessKeyId, secretAccessKey, bucket };
}

export function isMissingPodcastAssetsTableError(error: unknown): boolean {
  const err = error as { code?: string; message?: string; details?: string } | null;
  const text = `${err?.message || ""} ${err?.details || ""}`;
  return (
    err?.code === "PGRST205" ||
    err?.code === "42P01" ||
    /podcast_visual_assets.*does not exist|could not find the table .*podcast_visual_assets|schema cache/i.test(text)
  );
}

function wrapDbError(error: unknown): never {
  if (isMissingPodcastAssetsTableError(error)) {
    throw new StudioRequestError(
      "The podcast_visual_assets table is not set up yet. Run supabase/migrations/20261229160000_podcast_visual_assets.sql in Supabase SQL Editor and retry.",
      503,
    );
  }
  const err = error as { code?: string; message?: string } | null;
  if (err?.code === "23505") {
    throw new StudioRequestError("A Podcast Asset with that R2 key already exists.", 409);
  }
  if (err?.code === "23514") {
    throw new StudioRequestError(err.message || "Invalid Podcast Asset field value.", 400);
  }
  throw error instanceof Error ? error : new StudioRequestError("Database operation failed.", 500);
}

export function assertPodcastAssetOwner(
  asset: { owner_email?: string | null } | null | undefined,
  userEmail: string,
): void {
  const expected = userEmail.trim().toLowerCase();
  const actual = (asset?.owner_email || "").trim().toLowerCase();
  if (!expected || !actual || actual !== expected) {
    throw new StudioRequestError("You do not have permission to access or modify this Podcast Asset.", 403);
  }
}

export async function signPodcastAssetPreviewUrl(r2Key: string, mimeType?: string): Promise<string | null> {
  if (!isValidPodcastAssetKey(r2Key)) return null;
  const conf = r2EnvConfig();
  if (!conf) return null;
  return presignR2GetUrl({
    ...conf,
    key: r2Key,
    contentType: mimeType || mimeTypeForPodcastAsset(r2Key) || "image/png",
    expiresSeconds: 1800,
  });
}

async function withPreviewUrl(row: PodcastVisualAssetRow): Promise<PodcastVisualAsset> {
  const asset = normalizePodcastVisualAsset(row);
  asset.preview_url = await signPodcastAssetPreviewUrl(asset.r2_key, asset.mime_type);
  return asset;
}

export const PODCAST_ASSET_PAGE_SIZE = 500;
const MAX_PODCAST_ASSET_PAGES = 40;

/**
 * Fetch every podcast_visual_assets row owned by `ownerEmail` across PostgREST pages.
 * Uses a stable (updated_at DESC, id ASC) ordering and deduplicates by id so rows are
 * never skipped or duplicated across page boundaries when timestamps tie or update.
 */
export async function fetchAllPodcastVisualAssetRows(
  db: SupabaseClient,
  ownerEmail: string,
  options?: {
    select?: string;
    pageSize?: number;
    maxPages?: number;
  },
): Promise<{ rows: PodcastVisualAssetRow[]; error: unknown | null }> {
  const owner = ownerEmail.trim().toLowerCase();
  const columns = options?.select || SELECT_COLUMNS;
  const pageSize = Math.max(1, Math.min(1000, Math.round(options?.pageSize ?? PODCAST_ASSET_PAGE_SIZE)));
  const maxPages = Math.max(1, Math.round(options?.maxPages ?? MAX_PODCAST_ASSET_PAGES));
  const rows: PodcastVisualAssetRow[] = [];
  const seenIds = new Set<string>();

  for (let page = 0; page < maxPages; page += 1) {
    const start = page * pageSize;
    const end = start + pageSize - 1;
    const { data, error } = await db
      .from(TABLE)
      .select(columns)
      .eq("owner_email", owner)
      .order("updated_at", { ascending: false })
      .order("id", { ascending: true })
      .range(start, end);

    if (error) return { rows: [], error };
    const batch = (data || []) as unknown as PodcastVisualAssetRow[];
    for (const row of batch) {
      const rowId = typeof row?.id === "string" ? row.id : "";
      if (rowId) {
        if (seenIds.has(rowId)) continue;
        seenIds.add(rowId);
      }
      rows.push(row);
    }
    if (batch.length < pageSize) break;
  }

  return { rows, error: null };
}

export async function listPodcastVisualAssets(
  db: SupabaseClient,
  ownerEmail: string,
  filters?: {
    query?: string;
    category?: string;
    organSystem?: string;
    verified?: "all" | "verified" | "unverified" | boolean;
  },
): Promise<{
  ok: true;
  assets: PodcastVisualAsset[];
  counts: { total: number; verified: number; unverified: number };
}> {
  const { rows, error } = await fetchAllPodcastVisualAssetRows(db, ownerEmail);

  if (error) wrapDbError(error);
  const all = rows.map((row) => normalizePodcastVisualAsset(row));
  const verifiedCount = all.filter((item) => item.verified).length;
  const filtered = filterPodcastAssetsForVault(all, filters || {});
  const withUrls = await Promise.all(
    filtered.map(async (item) => ({
      ...item,
      preview_url: await signPodcastAssetPreviewUrl(item.r2_key, item.mime_type),
    })),
  );
  return {
    ok: true,
    assets: withUrls,
    counts: {
      total: all.length,
      verified: verifiedCount,
      unverified: all.length - verifiedCount,
    },
  };
}

export async function uploadPodcastVisualAsset(
  db: SupabaseClient,
  ownerEmail: string,
  params: {
    filename: string;
    mimeType?: string;
    bytes: Buffer;
    metadata?: Record<string, unknown>;
  },
): Promise<{ ok: true; asset: PodcastVisualAsset; message: string }> {
  const checked = validateImageUploadMeta({
    filename: params.filename,
    mimeType: params.mimeType,
    sizeBytes: params.bytes.byteLength,
  });
  if (!checked.ok) {
    throw new StudioRequestError(checked.error, checked.status);
  }
  const dims = extractImageDimensions(params.bytes);
  const r2Key = `${PODCAST_ASSET_R2_PREFIX}${crypto.randomUUID()}-${checked.filename}`;
  const validated = validatePodcastAssetCreate(params.metadata || {}, {
    owner_email: ownerEmail,
    r2_key: r2Key,
    filename: checked.filename,
    mime_type: checked.mimeType,
    width: dims.width,
    height: dims.height,
  });
  if (!validated.ok) {
    throw new StudioRequestError(validated.error, 400);
  }

  const { client, bucket } = await r2Client();
  await client.send(
    new PutObjectCommand({
      Bucket: bucket,
      Key: r2Key,
      Body: params.bytes,
      ContentLength: params.bytes.byteLength,
      ContentType: checked.mimeType,
    }),
  );

  const { data, error } = await db
    .from(TABLE)
    .insert(validated.data)
    .select(SELECT_COLUMNS)
    .single();

  if (error) {
    await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: r2Key })).catch(() => undefined);
    wrapDbError(error);
  }

  const asset = await withPreviewUrl(data as unknown as PodcastVisualAssetRow);
  return { ok: true, asset, message: "Podcast asset uploaded." };
}

export async function registerExistingPodcastVisualAsset(
  db: SupabaseClient,
  ownerEmail: string,
  input: Record<string, unknown>,
): Promise<{ ok: true; asset: PodcastVisualAsset; alreadyRegistered: boolean; message: string }> {
  const rawKey = typeof input.r2_key === "string" ? input.r2_key.trim() : "";
  if (!isValidPodcastAssetKey(rawKey)) {
    throw new StudioRequestError(
      "Provide a valid R2 key under podcast-assets/ ending in .png, .jpg, .jpeg, or .webp.",
      400,
    );
  }

  const existingResult = await db
    .from(TABLE)
    .select(SELECT_COLUMNS)
    .eq("r2_key", rawKey)
    .maybeSingle();
  if (existingResult.error) wrapDbError(existingResult.error);
  if (existingResult.data) {
    const existingRow = existingResult.data as unknown as PodcastVisualAssetRow;
    assertPodcastAssetOwner(existingRow, ownerEmail);
    const asset = await withPreviewUrl(existingRow);
    return {
      ok: true,
      asset,
      alreadyRegistered: true,
      message: "Existing podcast asset is already registered.",
    };
  }

  const { client, bucket } = await r2Client();
  let head;
  try {
    head = await client.send(new HeadObjectCommand({ Bucket: bucket, Key: rawKey }));
  } catch {
    throw new StudioRequestError("That R2 object does not exist under podcast-assets/.", 404);
  }
  const sizeBytes = Number(head.ContentLength || 0);
  if (sizeBytes > PODCAST_ASSET_MAX_BYTES) {
    throw new StudioRequestError("Referenced R2 image exceeds the 12 MiB Podcast Asset limit.", 413);
  }
  const filename = safePodcastAssetFilename(
    typeof input.filename === "string" && input.filename.trim() ? input.filename : rawKey.split("/").pop() || "slide.png",
  );
  const mimeType = mimeTypeForPodcastAsset(filename, typeof input.mime_type === "string" ? input.mime_type : head.ContentType);
  if (!mimeType) {
    throw new StudioRequestError("Only PNG, JPG/JPEG, and WebP objects can be registered as Podcast Assets.", 415);
  }

  const validated = validatePodcastAssetCreate(input, {
    owner_email: ownerEmail,
    r2_key: rawKey,
    filename,
    mime_type: mimeType,
    width: null,
    height: null,
  });
  if (!validated.ok) throw new StudioRequestError(validated.error, 400);

  const { data, error } = await db
    .from(TABLE)
    .insert(validated.data)
    .select(SELECT_COLUMNS)
    .single();
  if (error) wrapDbError(error);

  const asset = await withPreviewUrl(data as unknown as PodcastVisualAssetRow);
  return {
    ok: true,
    asset,
    alreadyRegistered: false,
    message: "Existing R2 object registered in Podcast Assets.",
  };
}

export async function findOwnedPodcastVisualAsset(
  db: SupabaseClient,
  ownerEmail: string,
  id: string,
): Promise<PodcastVisualAssetRow> {
  const validId = jobIdOf(id);
  if (!validId) throw new StudioRequestError("Provide a valid Podcast Asset ID.", 400);
  const { data, error } = await db
    .from(TABLE)
    .select(SELECT_COLUMNS)
    .eq("id", validId)
    .maybeSingle();
  if (error) wrapDbError(error);
  if (!data) throw new StudioRequestError("Podcast Asset not found.", 404);
  const row = data as unknown as PodcastVisualAssetRow;
  assertPodcastAssetOwner(row, ownerEmail);
  return row;
}

export async function updatePodcastVisualAsset(
  db: SupabaseClient,
  ownerEmail: string,
  id: string,
  input: Record<string, unknown>,
): Promise<{ ok: true; asset: PodcastVisualAsset; message: string }> {
  const existing = await findOwnedPodcastVisualAsset(db, ownerEmail, id);
  const validated = validatePodcastAssetPatch(input);
  if (!validated.ok) throw new StudioRequestError(validated.error, 400);

  const { data, error } = await db
    .from(TABLE)
    .update(validated.patch)
    .eq("id", existing.id)
    .eq("owner_email", ownerEmail.trim().toLowerCase())
    .select(SELECT_COLUMNS)
    .single();
  if (error) wrapDbError(error);

  const asset = await withPreviewUrl(data as unknown as PodcastVisualAssetRow);
  return {
    ok: true,
    asset,
    message: asset.verified ? "Asset verified and saved for strict cutaways." : "Podcast asset draft saved.",
  };
}

export async function deletePodcastVisualAsset(
  db: SupabaseClient,
  ownerEmail: string,
  id: string,
): Promise<{ ok: true; deletedId: string; message: string }> {
  const existing = await findOwnedPodcastVisualAsset(db, ownerEmail, id);
  if (isValidPodcastAssetKey(existing.r2_key)) {
    const { client, bucket } = await r2Client();
    try {
      await client.send(new DeleteObjectCommand({ Bucket: bucket, Key: existing.r2_key }));
    } catch (err) {
      const code = (err as { name?: string; $metadata?: { httpStatusCode?: number } } | null);
      if (code?.name !== "NoSuchKey" && code?.$metadata?.httpStatusCode !== 404) {
        throw new StudioRequestError("Could not remove the image object from R2 storage.", 502);
      }
    }
  }

  const { error } = await db
    .from(TABLE)
    .delete()
    .eq("id", existing.id)
    .eq("owner_email", ownerEmail.trim().toLowerCase());
  if (error) wrapDbError(error);

  return {
    ok: true,
    deletedId: existing.id,
    message: "Podcast asset and R2 image deleted.",
  };
}

export async function readPodcastAssetBytesFromR2(r2Key: string): Promise<{ bytes: Uint8Array; mimeType: string }> {
  if (!isValidPodcastAssetKey(r2Key)) {
    throw new StudioRequestError("Invalid podcast-assets R2 key.", 400);
  }
  const { client, bucket } = await r2Client();
  let response;
  try {
    response = await client.send(new GetObjectCommand({ Bucket: bucket, Key: r2Key }));
  } catch {
    throw new StudioRequestError("Could not read that image from R2 storage.", 404);
  }
  if ((response.ContentLength || 0) > PODCAST_ASSET_MAX_BYTES) {
    throw new StudioRequestError("Image exceeds the 12 MiB limit for AI Vision auto-labeling.", 413);
  }
  if (!response.Body) throw new StudioRequestError("Podcast asset image body is empty.", 404);
  const bytes = await response.Body.transformToByteArray();
  const mimeType = mimeTypeForPodcastAsset(r2Key, response.ContentType) || "image/png";
  return { bytes, mimeType };
}

function bytesToBase64(bytes: Uint8Array): string {
  if (typeof Buffer !== "undefined") {
    return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString("base64");
  }
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function buildAutoLabelVisionPrompt(hint?: string, filename?: string): string {
  const cleanHint = sanitizeAssetText(hint, 240);
  const cleanFile = sanitizeAssetText(filename, 140);
  return [
    "You are an expert medical, histology, and anatomy educator labeling a visual asset for an exam-accurate podcast cutaway vault.",
    "Inspect the image carefully and return ONLY a valid JSON object (no markdown fences, no commentary) with these exact keys:",
    "{",
    '  "title": "Concise canonical display title, e.g. Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",',
    '  "category": "one of: histology_slide | anatomy_model | diagram | clinical_image | pathway_chart | other",',
    '  "organ_system": "Single concise organ system or discipline, e.g. Respiratory, Cardiovascular, Renal, Neuroanatomy, Histology",',
    '  "stain_or_modality": "Exact stain or modality visible, e.g. H&E, PAS, Masson Trichrome, 3D Plastic Model, Schematic, CT, MRI",',
    '  "primary_concepts": ["3 to 6 exact high-yield lowercase medical terms this image specifically proves"],',
    '  "synonyms": ["alternate names, abbreviations, eponyms, lowercase"],',
    '  "visible_structures": ["specific labeled or clearly visible anatomical/histological features inside the image, lowercase"],',
    '  "negative_tags": ["3 to 8 high-risk look-alike tissues, organs, or differential concepts this image MUST NEVER be matched to, lowercase"],',
    '  "caption_label": "Short clean on-screen overlay label (<= 70 chars) safe to display over a video cutaway",',
    '  "exam_notes": "2 to 4 concise high-yield exam pearls / distinguishing visual cues for script writers"',
    "}",
    "Rules:",
    "- Be medically conservative and accurate. Never invent labels that are not supported by the image.",
    "- negative_tags are CRITICAL to prevent misleading exam cutaways: list classic confusable differentials (for example, for trachea pseudostratified ciliated columnar epithelium, include stratified squamous epithelium, simple columnar epithelium, transitional epithelium, stratified cuboidal epithelium).",
    "- Use lowercase strings inside all arrays.",
    cleanHint ? `- User context/course hint: ${cleanHint}` : "",
    cleanFile ? `- Original filename: ${cleanFile}` : "",
  ]
    .filter(Boolean)
    .join("\n");
}

export async function autoLabelPodcastAssetImage(params: {
  bytes: Uint8Array;
  mimeType: string;
  filename?: string;
  hint?: string;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
}): Promise<{ draft: PodcastAssetAutoLabelDraft; model: string }> {
  const apiKey = (
    runtimeEnv("GEMINI_API_KEY") ||
    runtimeEnv("GOOGLE_API_KEY") ||
    runtimeEnv("GOOGLE_GENERATIVE_AI_API_KEY")
  )
    .trim()
    .replace(/^["']|["']$/g, "");
  if (!apiKey) {
    throw new StudioRequestError(
      "AI Vision auto-labeling requires GEMINI_API_KEY to be configured on the Cloudflare Worker.",
      503,
    );
  }
  if (!params.bytes.byteLength || params.bytes.byteLength > PODCAST_ASSET_MAX_BYTES) {
    throw new StudioRequestError("Image size must be between 1 byte and 12 MiB for AI Vision auto-labeling.", 413);
  }

  const configuredVision = runtimeEnv("STUDIO_VISION_MODEL").trim();
  const configuredScript = runtimeEnv("STUDIO_SCRIPT_MODEL").trim();
  const models = Array.from(
    new Set(
      [
        configuredVision,
        configuredScript,
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-2.0-flash",
      ].filter(Boolean),
    ),
  );

  const prompt = buildAutoLabelVisionPrompt(params.hint, params.filename);
  const base64 = bytesToBase64(params.bytes);
  const fetchFn = params.fetchImpl || fetch;
  const timeoutMs = params.timeoutMs ?? 24_000;
  const failures: string[] = [];

  for (const model of models) {
    try {
      const response = await fetchFn(GEMINI_API + encodeURIComponent(model) + ":generateContent", {
        method: "POST",
        cache: "no-store",
        signal: AbortSignal.timeout(timeoutMs),
        headers: {
          "Content-Type": "application/json",
          "x-goog-api-key": apiKey,
        },
        body: JSON.stringify({
          contents: [
            {
              parts: [
                { text: prompt },
                { inline_data: { mime_type: params.mimeType, data: base64 } },
              ],
            },
          ],
          generationConfig: {
            responseMimeType: "application/json",
            maxOutputTokens: 1400,
            temperature: 0.2,
            ...(model.includes("3.")
              ? { thinkingConfig: { thinkingLevel: "MINIMAL" } }
              : model === "gemini-2.5-flash"
                ? { thinkingConfig: { thinkingBudget: 0 } }
                : {}),
          },
        }),
      });

      if (!response.ok) {
        const detail = await readUpstreamErrorDetail(response, 160);
        failures.push(`${model}: HTTP ${response.status}${detail ? ` (${detail})` : ""}`);
        continue;
      }

      const payload = (await response.json()) as GeminiReply;
      const rawText =
        payload.candidates?.[0]?.content?.parts
          ?.filter((part) => !part.thought)
          .map((part) => part.text || "")
          .join("") || "";
      const draft = parseAutoLabelResponse(rawText, params.filename);
      // Enforce human verification gate unconditionally
      return { draft: { ...draft, verified: false }, model };
    } catch (error) {
      const reason = error instanceof Error ? error.message : "Unknown vision error";
      failures.push(`${model}: ${reason}`);
    }
  }

  throw new StudioRequestError(
    `AI Vision auto-labeling failed across available Gemini models. ${failures.slice(0, 2).join("; ")}`.trim(),
    502,
  );
}
