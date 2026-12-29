export const PODCAST_ASSET_R2_PREFIX = "podcast-assets/";
export const PODCAST_ASSET_MAX_BYTES = 12 * 1024 * 1024; // 12 MiB per image

export const PODCAST_ASSET_CATEGORIES = [
  "histology_slide",
  "anatomy_model",
  "diagram",
  "clinical_image",
  "pathway_chart",
  "other",
] as const;

export type PodcastAssetCategory = (typeof PODCAST_ASSET_CATEGORIES)[number];

export const PODCAST_ASSET_CATEGORY_LABELS: Record<PodcastAssetCategory, string> = {
  histology_slide: "Histology Slide",
  anatomy_model: "Anatomy Model",
  diagram: "Diagram",
  clinical_image: "Clinical Image",
  pathway_chart: "Pathway Chart",
  other: "Other",
};

export const PODCAST_COPYRIGHT_STATUSES = [
  "original",
  "open_license",
  "personal_study",
  "restricted",
] as const;

export type PodcastCopyrightStatus = (typeof PODCAST_COPYRIGHT_STATUSES)[number];

export const PODCAST_COPYRIGHT_LABELS: Record<PodcastCopyrightStatus, string> = {
  original: "Original",
  open_license: "Open License",
  personal_study: "Personal Study",
  restricted: "Restricted",
};

export const PODCAST_ASSET_ALLOWED_MIMES = [
  "image/png",
  "image/jpeg",
  "image/webp",
] as const;

export type PodcastAssetMime = (typeof PODCAST_ASSET_ALLOWED_MIMES)[number];

export type PodcastVisualAssetRow = {
  id: string;
  owner_email: string;
  r2_key: string;
  filename: string;
  mime_type: string;
  width: number | null;
  height: number | null;
  title: string;
  category: PodcastAssetCategory | string;
  organ_system: string | null;
  stain_or_modality: string | null;
  primary_concepts: string[] | null;
  synonyms: string[] | null;
  visible_structures: string[] | null;
  negative_tags: string[] | null;
  caption_label: string | null;
  exam_notes: string | null;
  copyright_status: PodcastCopyrightStatus | string;
  verified: boolean;
  usage_count: number;
  created_at: string;
  updated_at: string;
};

export type PodcastVisualAsset = {
  id: string;
  owner_email: string;
  r2_key: string;
  filename: string;
  mime_type: string;
  width: number | null;
  height: number | null;
  title: string;
  category: PodcastAssetCategory;
  organ_system: string;
  stain_or_modality: string;
  primary_concepts: string[];
  synonyms: string[];
  visible_structures: string[];
  negative_tags: string[];
  caption_label: string;
  exam_notes: string;
  copyright_status: PodcastCopyrightStatus;
  verified: boolean;
  usage_count: number;
  created_at: string;
  updated_at: string;
  preview_url?: string | null;
};

export type PodcastAssetAutoLabelDraft = {
  title: string;
  category: PodcastAssetCategory;
  organ_system: string;
  stain_or_modality: string;
  primary_concepts: string[];
  synonyms: string[];
  visible_structures: string[];
  negative_tags: string[];
  caption_label: string;
  exam_notes: string;
  verified: false;
};

export type PodcastAssetMatchOptions = {
  verifiedOnly?: boolean;
  excludeRestricted?: boolean;
  category?: PodcastAssetCategory | "";
  organSystem?: string;
  minScore?: number;
  limit?: number;
};

export type PodcastAssetMatchEvaluation = {
  asset: PodcastVisualAsset;
  eligible: boolean;
  score: number;
  rejectedReason?: "unverified" | "restricted" | "category_mismatch" | "organ_mismatch" | "negative_tag" | "below_threshold";
  rejectedByNegativeTag?: string;
  matchedTerms: string[];
  matchedFields: string[];
};

export type PodcastAssetMatchResult = {
  asset: PodcastVisualAsset;
  score: number;
  matchedTerms: string[];
  matchedFields: string[];
  reason: string;
};

const STOPWORDS = new Set([
  "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
  "in", "into", "is", "it", "its", "of", "on", "or", "per", "that", "the",
  "their", "this", "to", "via", "was", "were", "what", "when", "where", "which",
  "with", "you", "your", "our", "can", "also", "shows", "showing", "seen",
]);

const CATEGORY_SET = new Set<string>(PODCAST_ASSET_CATEGORIES);
const COPYRIGHT_SET = new Set<string>(PODCAST_COPYRIGHT_STATUSES);
const MIME_SET = new Set<string>(PODCAST_ASSET_ALLOWED_MIMES);

export function sanitizeAssetText(value: unknown, maxLength: number): string {
  if (typeof value !== "string") return "";
  return value
    .replace(/[\0-\x08\x0b\x0c\x0e-\x1f<>]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLength);
}

export function sanitizeMultilineText(value: unknown, maxLength: number): string {
  if (typeof value !== "string") return "";
  return value
    .replace(/[\0-\x08\x0b\x0c\x0e-\x1f<>]/g, " ")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
    .slice(0, maxLength);
}

/**
 * Normalize a semantic tag array (lowercase, trimmed, deduplicated, bounded).
 * Accepts either string[] or a comma/semicolon/newline-delimited string.
 */
export function normalizeTagList(
  input: unknown,
  options?: { maxItems?: number; maxLength?: number },
): string[] {
  const maxItems = options?.maxItems ?? 30;
  const maxLength = options?.maxLength ?? 80;
  const rawList = Array.isArray(input)
    ? input
    : typeof input === "string"
      ? input.split(/[,;\n]/)
      : [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of rawList) {
    if (typeof item !== "string") continue;
    const cleaned = item
      .replace(/[\0-\x1f<>]/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase()
      .slice(0, maxLength)
      .trim();
    if (!cleaned || seen.has(cleaned)) continue;
    seen.add(cleaned);
    out.push(cleaned);
    if (out.length >= maxItems) break;
  }
  return out;
}

export function normalizePodcastAssetCategory(value: unknown): PodcastAssetCategory {
  if (typeof value !== "string") return "other";
  const key = value.trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (CATEGORY_SET.has(key)) return key as PodcastAssetCategory;
  if (key.includes("histolog") || key.includes("microscop") || key.includes("slide")) return "histology_slide";
  if (key.includes("anatom") || key.includes("model") || key.includes("cadaver")) return "anatomy_model";
  if (key.includes("pathway") || key.includes("cascade") || key.includes("flowchart") || key.includes("cycle")) return "pathway_chart";
  if (key.includes("clinical") || key.includes("radiolog") || key.includes("xray") || key.includes("ct") || key.includes("mri") || key.includes("ultrasound")) return "clinical_image";
  if (key.includes("diagram") || key.includes("schematic") || key.includes("illustration") || key.includes("chart")) return "diagram";
  return "other";
}

export function isStrictPodcastAssetCategory(value: unknown): value is PodcastAssetCategory {
  return typeof value === "string" && CATEGORY_SET.has(value.trim());
}

export function normalizeCopyrightStatus(value: unknown): PodcastCopyrightStatus {
  if (typeof value !== "string") return "personal_study";
  const key = value.trim().toLowerCase().replace(/[\s-]+/g, "_");
  if (COPYRIGHT_SET.has(key)) return key as PodcastCopyrightStatus;
  return "personal_study";
}

export function isStrictCopyrightStatus(value: unknown): value is PodcastCopyrightStatus {
  return typeof value === "string" && COPYRIGHT_SET.has(value.trim());
}

export function isValidPodcastAssetKey(key: unknown): key is string {
  if (typeof key !== "string") return false;
  const trimmed = key.trim();
  if (!trimmed.startsWith(PODCAST_ASSET_R2_PREFIX)) return false;
  if (trimmed.includes("//") || trimmed.split("/").includes("..")) return false;
  return /^podcast-assets\/[A-Za-z0-9._/-]{1,240}\.(?:png|jpe?g|webp)$/i.test(trimmed);
}

export function safePodcastAssetFilename(raw: unknown): string {
  const base = typeof raw === "string" ? raw.split(/[\\/]/).pop() || "" : "";
  const cleaned = base
    .replace(/[\0-\x1f<>:"|?*\\]/g, "-")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 120);
  return cleaned || "slide.png";
}

export function mimeTypeForPodcastAsset(filenameOrKey: string, providedMime?: string): PodcastAssetMime | null {
  const normalizedProvided = (providedMime || "").toLowerCase().split(";")[0].trim();
  if (normalizedProvided === "image/jpg") return "image/jpeg";
  if (MIME_SET.has(normalizedProvided)) return normalizedProvided as PodcastAssetMime;
  const clean = filenameOrKey.split("?")[0].trim().toLowerCase();
  if (clean.endsWith(".png")) return "image/png";
  if (clean.endsWith(".jpg") || clean.endsWith(".jpeg")) return "image/jpeg";
  if (clean.endsWith(".webp")) return "image/webp";
  return null;
}

export function validateImageUploadMeta(params: {
  filename: string;
  mimeType?: string;
  sizeBytes: number;
}): { ok: true; filename: string; mimeType: PodcastAssetMime } | { ok: false; status: number; error: string } {
  const filename = safePodcastAssetFilename(params.filename);
  const provided = (params.mimeType || "").toLowerCase().split(";")[0].trim();
  if (provided && provided !== "application/octet-stream" && provided !== "image/jpg" && !MIME_SET.has(provided)) {
    return { ok: false, status: 415, error: "Only PNG, JPG/JPEG, and WebP images are supported for Podcast Assets." };
  }
  const resolvedMime = mimeTypeForPodcastAsset(filename, provided === "application/octet-stream" ? "" : provided);
  if (!resolvedMime) {
    return { ok: false, status: 415, error: "Only PNG, JPG/JPEG, and WebP images are supported for Podcast Assets." };
  }
  if (!Number.isFinite(params.sizeBytes) || params.sizeBytes <= 0) {
    return { ok: false, status: 400, error: "Uploaded image file is empty." };
  }
  if (params.sizeBytes > PODCAST_ASSET_MAX_BYTES) {
    return { ok: false, status: 413, error: "Image exceeds the 12 MiB Podcast Asset limit." };
  }
  const ext = resolvedMime === "image/png" ? ".png" : resolvedMime === "image/webp" ? ".webp" : ".jpg";
  const finalFilename = /\.(?:png|jpe?g|webp)$/i.test(filename) ? filename : `${filename}${ext}`;
  return { ok: true, filename: finalFilename, mimeType: resolvedMime };
}

export function defaultTitleFromFilename(filename: string): string {
  const stem = safePodcastAssetFilename(filename)
    .replace(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-/i, "")
    .replace(/\.(?:png|jpe?g|webp)$/i, "")
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!stem) return "Untitled Lecture Asset";
  return stem
    .split(" ")
    .map((word) => (word.length <= 2 ? word.toUpperCase() : word[0].toUpperCase() + word.slice(1)))
    .join(" ")
    .slice(0, 180);
}

/**
 * Zero-dependency PNG / JPEG / WebP image dimension reader.
 */
export function extractImageDimensions(bytes: Uint8Array): { width: number | null; height: number | null } {
  if (!bytes || bytes.byteLength < 16) return { width: null, height: null };
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);

  // PNG: 8-byte signature + IHDR chunk (width @ 16, height @ 20)
  if (
    bytes.byteLength >= 24 &&
    bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47 &&
    bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a && bytes[7] === 0x0a
  ) {
    const width = view.getUint32(16, false);
    const height = view.getUint32(20, false);
    if (width > 0 && height > 0 && width <= 32768 && height <= 32768) return { width, height };
  }

  // WebP: RIFF....WEBP
  if (
    bytes.byteLength >= 30 &&
    bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46 &&
    bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50
  ) {
    const chunk = String.fromCharCode(bytes[12], bytes[13], bytes[14], bytes[15]);
    if (chunk === "VP8X" && bytes.byteLength >= 30) {
      const width = 1 + (bytes[24] | (bytes[25] << 8) | (bytes[26] << 16));
      const height = 1 + (bytes[27] | (bytes[28] << 8) | (bytes[29] << 16));
      if (width > 0 && height > 0) return { width, height };
    } else if (chunk === "VP8 " && bytes.byteLength >= 30 && bytes[23] === 0x9d && bytes[24] === 0x01 && bytes[25] === 0x2a) {
      const width = view.getUint16(26, true) & 0x3fff;
      const height = view.getUint16(28, true) & 0x3fff;
      if (width > 0 && height > 0) return { width, height };
    } else if (chunk === "VP8L" && bytes.byteLength >= 25 && bytes[20] === 0x2f) {
      const bits = view.getUint32(21, true);
      const width = (bits & 0x3fff) + 1;
      const height = ((bits >> 14) & 0x3fff) + 1;
      if (width > 0 && height > 0) return { width, height };
    }
  }

  // JPEG: 0xFFD8 followed by marker segments until SOF0..SOF15 (excluding DHT/JPG/DAC)
  if (bytes[0] === 0xff && bytes[1] === 0xd8) {
    let offset = 2;
    while (offset + 4 < bytes.byteLength) {
      if (bytes[offset] !== 0xff) break;
      while (offset < bytes.byteLength && bytes[offset] === 0xff) offset += 1;
      if (offset >= bytes.byteLength) break;
      const marker = bytes[offset++];
      if (marker === 0xd9 || marker === 0xda) break; // EOI or SOS
      if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
      if (offset + 2 > bytes.byteLength) break;
      const segmentLen = view.getUint16(offset, false);
      if (segmentLen < 2 || offset + segmentLen > bytes.byteLength) break;
      const isSof = (marker >= 0xc0 && marker <= 0xcf) && marker !== 0xc4 && marker !== 0xc8 && marker !== 0xcc;
      if (isSof && segmentLen >= 7) {
        const height = view.getUint16(offset + 3, false);
        const width = view.getUint16(offset + 5, false);
        if (width > 0 && height > 0) return { width, height };
      }
      offset += segmentLen;
    }
  }

  return { width: null, height: null };
}

export function normalizePodcastVisualAsset(
  row: Partial<PodcastVisualAssetRow> & { id?: string; r2_key?: string; filename?: string; preview_url?: string | null },
): PodcastVisualAsset {
  const filename = sanitizeAssetText(row.filename || (row.r2_key ? row.r2_key.split("/").pop() : ""), 255) || "asset.png";
  const width = Number.isInteger(row.width) && Number(row.width) > 0 ? Number(row.width) : null;
  const height = Number.isInteger(row.height) && Number(row.height) > 0 ? Number(row.height) : null;
  return {
    id: typeof row.id === "string" ? row.id : "",
    owner_email: typeof row.owner_email === "string" ? row.owner_email.trim().toLowerCase() : "",
    r2_key: typeof row.r2_key === "string" ? row.r2_key.trim() : "",
    filename,
    mime_type: mimeTypeForPodcastAsset(filename, typeof row.mime_type === "string" ? row.mime_type : "") || "image/png",
    width,
    height,
    title: sanitizeAssetText(row.title, 180) || defaultTitleFromFilename(filename),
    category: normalizePodcastAssetCategory(row.category),
    organ_system: sanitizeAssetText(row.organ_system, 80),
    stain_or_modality: sanitizeAssetText(row.stain_or_modality, 80),
    primary_concepts: normalizeTagList(row.primary_concepts),
    synonyms: normalizeTagList(row.synonyms),
    visible_structures: normalizeTagList(row.visible_structures),
    negative_tags: normalizeTagList(row.negative_tags),
    caption_label: sanitizeAssetText(row.caption_label, 140),
    exam_notes: sanitizeMultilineText(row.exam_notes, 1600),
    copyright_status: normalizeCopyrightStatus(row.copyright_status),
    verified: row.verified === true,
    usage_count: Math.max(0, Math.floor(Number(row.usage_count) || 0)),
    created_at: typeof row.created_at === "string" ? row.created_at : "",
    updated_at: typeof row.updated_at === "string" ? row.updated_at : "",
    ...(row.preview_url !== undefined ? { preview_url: row.preview_url } : {}),
  };
}

export type ValidatedPodcastAssetCreate = {
  owner_email: string;
  r2_key: string;
  filename: string;
  mime_type: PodcastAssetMime;
  width: number | null;
  height: number | null;
  title: string;
  category: PodcastAssetCategory;
  organ_system: string;
  stain_or_modality: string;
  primary_concepts: string[];
  synonyms: string[];
  visible_structures: string[];
  negative_tags: string[];
  caption_label: string;
  exam_notes: string;
  copyright_status: PodcastCopyrightStatus;
  verified: boolean;
};

export function validatePodcastAssetCreate(
  input: Record<string, unknown>,
  defaults: {
    owner_email: string;
    r2_key: string;
    filename: string;
    mime_type: PodcastAssetMime;
    width?: number | null;
    height?: number | null;
  },
): { ok: true; data: ValidatedPodcastAssetCreate } | { ok: false; error: string } {
  const owner = defaults.owner_email.trim().toLowerCase();
  if (!owner) return { ok: false, error: "Owner email is required." };
  if (!isValidPodcastAssetKey(defaults.r2_key)) return { ok: false, error: "Invalid podcast-assets R2 key." };
  if (input.category !== undefined && input.category !== "" && !isStrictPodcastAssetCategory(input.category)) {
    return { ok: false, error: `Category must be one of: ${PODCAST_ASSET_CATEGORIES.join(", ")}.` };
  }
  if (input.copyright_status !== undefined && input.copyright_status !== "" && !isStrictCopyrightStatus(input.copyright_status)) {
    return { ok: false, error: `Copyright status must be one of: ${PODCAST_COPYRIGHT_STATUSES.join(", ")}.` };
  }
  const title = sanitizeAssetText(input.title, 180) || defaultTitleFromFilename(defaults.filename);
  if (!title) return { ok: false, error: "Title is required." };
  const parsedWidth = Number.isInteger(input.width) && Number(input.width) > 0
    ? Number(input.width)
    : (defaults.width && defaults.width > 0 ? defaults.width : null);
  const parsedHeight = Number.isInteger(input.height) && Number(input.height) > 0
    ? Number(input.height)
    : (defaults.height && defaults.height > 0 ? defaults.height : null);

  return {
    ok: true,
    data: {
      owner_email: owner,
      r2_key: defaults.r2_key.trim(),
      filename: safePodcastAssetFilename(defaults.filename),
      mime_type: defaults.mime_type,
      width: parsedWidth,
      height: parsedHeight,
      title,
      category: input.category ? normalizePodcastAssetCategory(input.category) : "other",
      organ_system: sanitizeAssetText(input.organ_system, 80),
      stain_or_modality: sanitizeAssetText(input.stain_or_modality, 80),
      primary_concepts: normalizeTagList(input.primary_concepts),
      synonyms: normalizeTagList(input.synonyms),
      visible_structures: normalizeTagList(input.visible_structures),
      negative_tags: normalizeTagList(input.negative_tags),
      caption_label: sanitizeAssetText(input.caption_label, 140),
      exam_notes: sanitizeMultilineText(input.exam_notes, 1600),
      copyright_status: input.copyright_status ? normalizeCopyrightStatus(input.copyright_status) : "personal_study",
      verified: input.verified === true,
    },
  };
}

export function validatePodcastAssetPatch(
  input: Record<string, unknown>,
): { ok: true; patch: Record<string, unknown> } | { ok: false; error: string } {
  const patch: Record<string, unknown> = {};

  if ("title" in input) {
    const title = sanitizeAssetText(input.title, 180);
    if (!title) return { ok: false, error: "Title cannot be empty." };
    patch.title = title;
  }
  if ("category" in input) {
    if (!isStrictPodcastAssetCategory(input.category)) {
      return { ok: false, error: `Category must be one of: ${PODCAST_ASSET_CATEGORIES.join(", ")}.` };
    }
    patch.category = input.category;
  }
  if ("organ_system" in input) patch.organ_system = sanitizeAssetText(input.organ_system, 80);
  if ("stain_or_modality" in input) patch.stain_or_modality = sanitizeAssetText(input.stain_or_modality, 80);
  if ("primary_concepts" in input) patch.primary_concepts = normalizeTagList(input.primary_concepts);
  if ("synonyms" in input) patch.synonyms = normalizeTagList(input.synonyms);
  if ("visible_structures" in input) patch.visible_structures = normalizeTagList(input.visible_structures);
  if ("negative_tags" in input) patch.negative_tags = normalizeTagList(input.negative_tags);
  if ("caption_label" in input) patch.caption_label = sanitizeAssetText(input.caption_label, 140);
  if ("exam_notes" in input) patch.exam_notes = sanitizeMultilineText(input.exam_notes, 1600);
  if ("copyright_status" in input) {
    if (!isStrictCopyrightStatus(input.copyright_status)) {
      return { ok: false, error: `Copyright status must be one of: ${PODCAST_COPYRIGHT_STATUSES.join(", ")}.` };
    }
    patch.copyright_status = input.copyright_status;
  }
  if ("verified" in input) {
    if (typeof input.verified !== "boolean") return { ok: false, error: "verified must be a boolean." };
    patch.verified = input.verified;
  }
  if ("width" in input) {
    const w = input.width === null ? null : Number(input.width);
    if (w !== null && (!Number.isInteger(w) || w <= 0)) return { ok: false, error: "width must be a positive integer or null." };
    patch.width = w;
  }
  if ("height" in input) {
    const h = input.height === null ? null : Number(input.height);
    if (h !== null && (!Number.isInteger(h) || h <= 0)) return { ok: false, error: "height must be a positive integer or null." };
    patch.height = h;
  }

  if (!Object.keys(patch).length) {
    return { ok: false, error: "Provide at least one editable asset field to update." };
  }
  return { ok: true, patch };
}

function normalizePhrase(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function stemToken(token: string): string {
  if (token.length <= 3) return token;
  if (token.endsWith("ies") && token.length > 5) return token.slice(0, -3) + "y";
  if (token.endsWith("es") && /(?:sh|ch|x|z|s)es$/.test(token)) return token.slice(0, -2);
  if (token.endsWith("s") && !token.endsWith("ss") && !token.endsWith("us") && !token.endsWith("is")) {
    return token.slice(0, -1);
  }
  return token;
}

function meaningfulTokens(normalized: string): string[] {
  return normalized
    .split(" ")
    .filter((token) => token.length >= 2 && !STOPWORDS.has(token))
    .map(stemToken);
}

function containsExactPhrase(normalizedQuery: string, normalizedTerm: string): boolean {
  if (!normalizedQuery || !normalizedTerm) return false;
  const paddedQuery = ` ${normalizedQuery} `;
  if (paddedQuery.includes(` ${normalizedTerm} `)) return true;
  // Also allow simple singular/plural match at end of phrase
  const words = normalizedTerm.split(" ");
  const last = words[words.length - 1];
  const stemmedLast = stemToken(last);
  const altLasts = new Set([stemmedLast, `${stemmedLast}s`, `${stemmedLast}es`]);
  for (const alt of altLasts) {
    const candidate = [...words.slice(0, -1), alt].join(" ");
    if (paddedQuery.includes(` ${candidate} `)) return true;
  }
  return false;
}

function termOverlapStrength(
  normalizedQuery: string,
  queryStemSet: Set<string>,
  rawTerm: string,
): "exact" | "all_tokens" | "partial" | "none" {
  const normalizedTerm = normalizePhrase(rawTerm);
  if (!normalizedTerm) return "none";
  if (containsExactPhrase(normalizedQuery, normalizedTerm)) return "exact";
  const tokens = meaningfulTokens(normalizedTerm);
  if (!tokens.length) return "none";
  let hits = 0;
  for (const token of tokens) {
    if (queryStemSet.has(token)) hits += 1;
  }
  if (hits === tokens.length) return "all_tokens";
  if (tokens.length >= 2 && hits >= 2 && hits / tokens.length >= 0.6) return "partial";
  return "none";
}

function negativeTagTriggered(
  normalizedQuery: string,
  queryStemSet: Set<string>,
  rawNegativeTag: string,
): boolean {
  const strength = termOverlapStrength(normalizedQuery, queryStemSet, rawNegativeTag);
  return strength === "exact" || strength === "all_tokens";
}

/**
 * Deterministically score a single PodcastVisualAsset against a query or podcast beat narration.
 * Enforces:
 * 1. verifiedOnly gate (default true for strict automatic cutaway matching)
 * 2. Strict negative_tags exclusion (ANY matching negative tag immediately rejects the asset)
 * 3. Weighted semantic scoring across primary_concepts, synonyms, visible_structures, title, organ_system, stain/modality, and exam_notes.
 */
export function evaluatePodcastAssetMatch(
  queryText: string,
  asset: PodcastVisualAsset,
  options?: PodcastAssetMatchOptions,
): PodcastAssetMatchEvaluation {
  const verifiedOnly = options?.verifiedOnly !== false;
  if (verifiedOnly && asset.verified !== true) {
    return { asset, eligible: false, score: 0, rejectedReason: "unverified", matchedTerms: [], matchedFields: [] };
  }
  if (options?.excludeRestricted && asset.copyright_status === "restricted") {
    return { asset, eligible: false, score: 0, rejectedReason: "restricted", matchedTerms: [], matchedFields: [] };
  }
  if (options?.category && asset.category !== options.category) {
    return { asset, eligible: false, score: 0, rejectedReason: "category_mismatch", matchedTerms: [], matchedFields: [] };
  }
  if (options?.organSystem && options.organSystem.trim()) {
    const wanted = normalizePhrase(options.organSystem);
    const actual = normalizePhrase(asset.organ_system);
    if (wanted && actual !== wanted && !actual.includes(wanted)) {
      return { asset, eligible: false, score: 0, rejectedReason: "organ_mismatch", matchedTerms: [], matchedFields: [] };
    }
  }

  const normalizedQuery = normalizePhrase(queryText);
  if (!normalizedQuery) {
    return { asset, eligible: false, score: 0, rejectedReason: "below_threshold", matchedTerms: [], matchedFields: [] };
  }
  const queryStems = meaningfulTokens(normalizedQuery);
  const queryStemSet = new Set(queryStems);

  // Strict negative_tags gate: reject unconditionally before any positive scoring.
  for (const neg of asset.negative_tags) {
    if (negativeTagTriggered(normalizedQuery, queryStemSet, neg)) {
      return {
        asset,
        eligible: false,
        score: 0,
        rejectedReason: "negative_tag",
        rejectedByNegativeTag: neg,
        matchedTerms: [],
        matchedFields: [],
      };
    }
  }

  let score = 0;
  const matchedTerms: string[] = [];
  const matchedFieldsSet = new Set<string>();
  const addTerm = (term: string, field: string) => {
    matchedFieldsSet.add(field);
    if (!matchedTerms.includes(term)) matchedTerms.push(term);
  };

  let primaryScore = 0;
  for (const concept of asset.primary_concepts) {
    const strength = termOverlapStrength(normalizedQuery, queryStemSet, concept);
    if (strength === "exact") {
      primaryScore += 42;
      addTerm(concept, "primary_concepts");
    } else if (strength === "all_tokens") {
      primaryScore += 36;
      addTerm(concept, "primary_concepts");
    } else if (strength === "partial") {
      primaryScore += 18;
      addTerm(concept, "primary_concepts");
    }
  }
  score += Math.min(primaryScore, 90);

  let synonymScore = 0;
  for (const syn of asset.synonyms) {
    const strength = termOverlapStrength(normalizedQuery, queryStemSet, syn);
    if (strength === "exact") {
      synonymScore += 30;
      addTerm(syn, "synonyms");
    } else if (strength === "all_tokens") {
      synonymScore += 25;
      addTerm(syn, "synonyms");
    } else if (strength === "partial") {
      synonymScore += 12;
      addTerm(syn, "synonyms");
    }
  }
  score += Math.min(synonymScore, 55);

  let structureScore = 0;
  for (const structure of asset.visible_structures) {
    const strength = termOverlapStrength(normalizedQuery, queryStemSet, structure);
    if (strength === "exact") {
      structureScore += 22;
      addTerm(structure, "visible_structures");
    } else if (strength === "all_tokens") {
      structureScore += 18;
      addTerm(structure, "visible_structures");
    } else if (strength === "partial") {
      structureScore += 9;
      addTerm(structure, "visible_structures");
    }
  }
  score += Math.min(structureScore, 44);

  // Title, organ system, stain/modality, caption_label, exam_notes bonuses
  const titleTokens = new Set(meaningfulTokens(normalizePhrase(asset.title)));
  let titleHits = 0;
  for (const stem of queryStemSet) {
    if (titleTokens.has(stem)) titleHits += 1;
  }
  if (titleHits > 0) {
    score += Math.min(20, titleHits * 6);
    matchedFieldsSet.add("title");
  }

  if (asset.organ_system) {
    const organStrength = termOverlapStrength(normalizedQuery, queryStemSet, asset.organ_system);
    if (organStrength === "exact" || organStrength === "all_tokens") {
      score += 10;
      addTerm(asset.organ_system.toLowerCase(), "organ_system");
    }
  }

  if (asset.stain_or_modality) {
    const stainStrength = termOverlapStrength(normalizedQuery, queryStemSet, asset.stain_or_modality);
    if (stainStrength === "exact" || stainStrength === "all_tokens") {
      score += 8;
      addTerm(asset.stain_or_modality.toLowerCase(), "stain_or_modality");
    }
  }

  if (asset.caption_label) {
    const captionTokens = new Set(meaningfulTokens(normalizePhrase(asset.caption_label)));
    let captionHits = 0;
    for (const stem of queryStemSet) {
      if (captionTokens.has(stem)) captionHits += 1;
    }
    if (captionHits >= 2) {
      score += Math.min(10, captionHits * 3);
      matchedFieldsSet.add("caption_label");
    }
  }

  if (asset.exam_notes) {
    const notesTokens = new Set(meaningfulTokens(normalizePhrase(asset.exam_notes)));
    let notesHits = 0;
    for (const stem of queryStemSet) {
      if (notesTokens.has(stem)) notesHits += 1;
    }
    if (notesHits >= 2) {
      score += Math.min(8, notesHits * 2);
      matchedFieldsSet.add("exam_notes");
    }
  }

  const minScore = options?.minScore ?? 18;
  if (score < minScore) {
    return {
      asset,
      eligible: false,
      score,
      rejectedReason: "below_threshold",
      matchedTerms,
      matchedFields: Array.from(matchedFieldsSet),
    };
  }

  return {
    asset,
    eligible: true,
    score,
    matchedTerms,
    matchedFields: Array.from(matchedFieldsSet),
  };
}

export function matchPodcastAssets(
  queryText: string,
  assets: PodcastVisualAsset[],
  options?: PodcastAssetMatchOptions,
): PodcastAssetMatchResult[] {
  const limit = Math.max(1, Math.min(50, options?.limit ?? 10));
  const matches: PodcastAssetMatchResult[] = [];
  for (const asset of assets) {
    const evaluation = evaluatePodcastAssetMatch(queryText, asset, options);
    if (!evaluation.eligible) continue;
    const summaryTerms = evaluation.matchedTerms.slice(0, 4).join(", ");
    const reason = summaryTerms
      ? `Matched ${evaluation.matchedFields.join(", ")}: ${summaryTerms}`
      : `Matched ${evaluation.matchedFields.join(", ")}`;
    matches.push({
      asset,
      score: evaluation.score,
      matchedTerms: evaluation.matchedTerms,
      matchedFields: evaluation.matchedFields,
      reason,
    });
  }
  matches.sort((a, b) =>
    b.score - a.score ||
    Number(b.asset.verified) - Number(a.asset.verified) ||
    a.asset.usage_count - b.asset.usage_count ||
    a.asset.title.localeCompare(b.asset.title),
  );
  return matches.slice(0, limit);
}

/**
 * Filter assets for the Studio Vault UI (includes all fields so users can locate assets
 * even when searching by negative tags or filename).
 */
export function filterPodcastAssetsForVault(
  assets: PodcastVisualAsset[],
  filters: {
    query?: string;
    category?: string;
    organSystem?: string;
    verified?: "all" | "verified" | "unverified" | boolean;
  },
): PodcastVisualAsset[] {
  const terms = (filters.query || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
  const category = (filters.category || "").trim();
  const organ = (filters.organSystem || "").trim().toLowerCase();
  const verifiedFilter = filters.verified;

  return assets.filter((asset) => {
    if (verifiedFilter === true || verifiedFilter === "verified") {
      if (!asset.verified) return false;
    } else if (verifiedFilter === false || verifiedFilter === "unverified") {
      if (asset.verified) return false;
    }
    if (category && category !== "all" && asset.category !== category) return false;
    if (organ && !asset.organ_system.toLowerCase().includes(organ)) return false;
    if (!terms.length) return true;
    const haystack = [
      asset.title,
      asset.filename,
      asset.category,
      PODCAST_ASSET_CATEGORY_LABELS[asset.category],
      asset.organ_system,
      asset.stain_or_modality,
      asset.caption_label,
      asset.exam_notes,
      ...asset.primary_concepts,
      ...asset.synonyms,
      ...asset.visible_structures,
      ...asset.negative_tags,
    ]
      .join(" ")
      .toLowerCase();
    return terms.every((term) => haystack.includes(term));
  });
}

function extractJsonObjectFromText(rawText: string): Record<string, unknown> {
  const cleaned = String(rawText || "")
    .trim()
    .replace(/^`{3}(?:json)?\s*|\s*`{3}$/gi, "")
    .trim();
  if (!cleaned) {
    throw new Error("AI vision model returned an empty response.");
  }
  const parseObj = (candidate: string): Record<string, unknown> => {
    const parsed: unknown = JSON.parse(candidate);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("AI vision response was not a JSON object.");
    }
    return parsed as Record<string, unknown>;
  };
  try {
    return parseObj(cleaned);
  } catch {
    const start = cleaned.indexOf("{");
    const end = cleaned.lastIndexOf("}");
    if (start >= 0 && end > start) {
      return parseObj(cleaned.slice(start, end + 1));
    }
    throw new Error("AI vision response could not be parsed as valid JSON.");
  }
}

/**
 * Parse and sanitize Gemini Vision auto-label output into a strict draft.
 * Guarantees verified is ALWAYS false — human verification is required before strict cutaways.
 */
export function parseAutoLabelResponse(
  rawText: string,
  fallbackFilename?: string,
): PodcastAssetAutoLabelDraft {
  const obj = extractJsonObjectFromText(rawText);
  const title = sanitizeAssetText(obj.title, 180) ||
    (fallbackFilename ? defaultTitleFromFilename(fallbackFilename) : "Untitled Lecture Asset");
  const category = normalizePodcastAssetCategory(obj.category);
  const organ_system = sanitizeAssetText(obj.organ_system, 80);
  const stain_or_modality = sanitizeAssetText(obj.stain_or_modality, 80);
  const primary_concepts = normalizeTagList(obj.primary_concepts);
  const synonyms = normalizeTagList(obj.synonyms);
  const visible_structures = normalizeTagList(obj.visible_structures);
  const negative_tags = normalizeTagList(obj.negative_tags);
  const caption_label = sanitizeAssetText(obj.caption_label, 140) || title.slice(0, 90);
  const exam_notes = sanitizeMultilineText(obj.exam_notes, 1600);

  return {
    title,
    category,
    organ_system,
    stain_or_modality,
    primary_concepts,
    synonyms,
    visible_structures,
    negative_tags,
    caption_label,
    exam_notes,
    verified: false,
  };
}
