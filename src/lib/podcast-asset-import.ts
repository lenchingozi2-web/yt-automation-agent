import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { inflateRawSync } from "node:zlib";
import {
  PODCAST_ASSET_CATEGORIES,
  PODCAST_COPYRIGHT_STATUSES,
  extractImageDimensions,
  isStrictCopyrightStatus,
  isStrictPodcastAssetCategory,
  isValidPodcastAssetKey,
  normalizeTagList,
  safePodcastAssetFilename,
  sanitizeAssetText,
  sanitizeMultilineText,
  validateImageUploadMeta,
  type PodcastAssetCategory,
  type PodcastAssetMime,
  type PodcastCopyrightStatus,
} from "./podcast-assets.ts";

export type BulkImportValidatedItem = {
  index: number;
  sourceFile: string;
  filename: string;
  mime_type: PodcastAssetMime;
  size_bytes: number;
  sha256: string;
  short_hash: string;
  r2_key: string;
  width: number | null;
  height: number | null;
  bytes: Uint8Array;
  row: {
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
    verified: false;
  };
};

export type BulkImportValidationError = {
  index: number;
  file?: string;
  error: string;
};

export type BulkImportDuplicate = {
  index: number;
  file: string;
  r2_key: string;
  sha256: string;
  reason: string;
};

export type BulkImportValidationResult = {
  validItems: BulkImportValidatedItem[];
  duplicateItems: BulkImportDuplicate[];
  errors: BulkImportValidationError[];
};

export type BulkImportStorageAdapter = {
  objectExists: (key: string) => Promise<boolean>;
  putObject: (key: string, bytes: Uint8Array, contentType: string) => Promise<void>;
};

export type BulkImportDbAdapter = {
  findByR2Keys: (keys: string[]) => Promise<{ r2_key: string; owner_email: string; verified: boolean }[]>;
  upsertRow: (row: Record<string, unknown>, isExisting: boolean) => Promise<void>;
};

export type BulkImportReport = {
  ok: boolean;
  dryRun: boolean;
  sourcePath: string;
  sourceType: "zip" | "directory";
  ownerEmail: string;
  totalEntries: number;
  uploaded: number;
  updatedMetadata: number;
  skippedDuplicates: number;
  validationErrors: BulkImportValidationError[];
  items: {
    file: string;
    r2_key: string;
    title: string;
    width: number | null;
    height: number | null;
    action: "uploaded" | "updated_metadata" | "skipped_duplicate" | "dry_run_upload" | "dry_run_skip";
  }[];
};

export function slugifySegment(value: string, fallback = "general", maxLen = 48): string {
  const cleaned = String(value || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, maxLen)
    .replace(/-+$/g, "");
  return cleaned || fallback;
}

export function sha256Hex(bytes: Uint8Array): string {
  return createHash("sha256").update(bytes).digest("hex");
}

function extForMime(mime: PodcastAssetMime): "png" | "jpg" | "webp" {
  if (mime === "image/png") return "png";
  if (mime === "image/webp") return "webp";
  return "jpg";
}

export function buildPodcastAssetR2Key(params: {
  organ_system?: string;
  category: PodcastAssetCategory;
  title: string;
  filename: string;
  sha256: string;
  mime_type: PodcastAssetMime;
}): string {
  const organSlug = slugifySegment(params.organ_system || "", "general", 36);
  const categorySlug = PODCAST_ASSET_CATEGORIES.includes(params.category) ? params.category : "other";
  const stem = params.title.trim() || params.filename.replace(/\.(?:png|jpe?g|webp)$/i, "");
  const nameSlug = slugifySegment(stem, "asset", 56);
  const shortHash = params.sha256.slice(0, 12).toLowerCase();
  const ext = extForMime(params.mime_type);
  const key = `podcast-assets/${organSlug}/${categorySlug}/${nameSlug}-${shortHash}.${ext}`;
  if (!isValidPodcastAssetKey(key)) {
    throw new Error(`Constructed invalid podcast-assets R2 key: ${key}`);
  }
  return key;
}

function normalizeArchivePath(rawPath: string): string | null {
  const replaced = rawPath.replace(/\\/g, "/").replace(/^\.\//, "");
  if (!replaced || replaced.endsWith("/") || replaced.startsWith("/")) return null;
  const segments = replaced.split("/").filter(Boolean);
  if (!segments.length || segments.some((seg) => seg === ".." || seg === ".")) {
    throw new Error(`Unsafe archive path detected: ${rawPath}`);
  }
  // Ignore macOS metadata folders
  if (segments[0] === "__MACOSX" || segments[segments.length - 1] === ".DS_Store") return null;
  return segments.join("/");
}

/**
 * Pure-Node ZIP archive reader supporting Store (method 0) and Deflate (method 8).
 * Works identically on Windows and Linux with zero external dependencies.
 */
export function readZipEntries(zipBytes: Uint8Array): Map<string, Uint8Array> {
  const buf = Buffer.from(zipBytes.buffer, zipBytes.byteOffset, zipBytes.byteLength);
  if (buf.length < 22) throw new Error("ZIP file is too small or corrupted.");

  // Locate End of Central Directory (EOCD) signature 0x06054b50
  const minOffset = Math.max(0, buf.length - 65557);
  let eocdOffset = -1;
  for (let i = buf.length - 22; i >= minOffset; i -= 1) {
    if (buf.readUInt32LE(i) === 0x06054b50) {
      eocdOffset = i;
      break;
    }
  }
  if (eocdOffset < 0) {
    throw new Error("Invalid ZIP archive: End of Central Directory header not found.");
  }

  const totalEntries = buf.readUInt16LE(eocdOffset + 10);
  const centralDirSize = buf.readUInt32LE(eocdOffset + 12);
  const centralDirOffset = buf.readUInt32LE(eocdOffset + 16);
  if (centralDirOffset + centralDirSize > buf.length) {
    throw new Error("Invalid ZIP archive: Central Directory out of bounds.");
  }

  const rawEntries = new Map<string, Uint8Array>();
  let cursor = centralDirOffset;
  for (let i = 0; i < totalEntries; i += 1) {
    if (cursor + 46 > buf.length || buf.readUInt32LE(cursor) !== 0x02014b50) {
      throw new Error("Invalid ZIP archive: Central Directory entry header mismatch.");
    }
    const compression = buf.readUInt16LE(cursor + 10);
    const compressedSize = buf.readUInt32LE(cursor + 20);
    const uncompressedSize = buf.readUInt32LE(cursor + 24);
    const fileNameLen = buf.readUInt16LE(cursor + 28);
    const extraLen = buf.readUInt16LE(cursor + 30);
    const commentLen = buf.readUInt16LE(cursor + 32);
    const localHeaderOffset = buf.readUInt32LE(cursor + 42);
    const rawName = buf.subarray(cursor + 46, cursor + 46 + fileNameLen).toString("utf8");
    cursor += 46 + fileNameLen + extraLen + commentLen;

    const normalized = normalizeArchivePath(rawName);
    if (!normalized) continue;

    if (localHeaderOffset + 30 > buf.length || buf.readUInt32LE(localHeaderOffset) !== 0x04034b50) {
      throw new Error(`Invalid ZIP archive: Local file header missing for ${rawName}.`);
    }
    const localNameLen = buf.readUInt16LE(localHeaderOffset + 26);
    const localExtraLen = buf.readUInt16LE(localHeaderOffset + 28);
    const dataStart = localHeaderOffset + 30 + localNameLen + localExtraLen;
    const dataEnd = dataStart + compressedSize;
    if (dataEnd > buf.length) {
      throw new Error(`Invalid ZIP archive: Truncated entry data for ${rawName}.`);
    }
    const compressed = buf.subarray(dataStart, dataEnd);
    let content: Uint8Array;
    if (compression === 0) {
      content = new Uint8Array(compressed);
    } else if (compression === 8) {
      const inflated = inflateRawSync(compressed);
      if (uncompressedSize && inflated.length !== uncompressedSize) {
        throw new Error(`Invalid ZIP archive: Decompressed size mismatch for ${rawName}.`);
      }
      content = new Uint8Array(inflated);
    } else {
      throw new Error(`Unsupported ZIP compression method (${compression}) for ${rawName}. Use standard Store or Deflate ZIP.`);
    }
    rawEntries.set(normalized, content);
  }

  return unwrapSingleRootFolder(rawEntries);
}

function unwrapSingleRootFolder(entries: Map<string, Uint8Array>): Map<string, Uint8Array> {
  if (entries.has("manifest.json")) return entries;
  const manifestPaths = Array.from(entries.keys()).filter((key) => key.endsWith("/manifest.json"));
  if (manifestPaths.length === 1) {
    const prefix = manifestPaths[0].slice(0, -"manifest.json".length);
    const stripped = new Map<string, Uint8Array>();
    for (const [key, value] of entries.entries()) {
      if (key.startsWith(prefix)) {
        stripped.set(key.slice(prefix.length), value);
      }
    }
    return stripped;
  }
  return entries;
}

function collectDirectoryFiles(rootDir: string): Map<string, Uint8Array> {
  const entries = new Map<string, Uint8Array>();
  const walk = (currentDir: string, relativePrefix: string) => {
    for (const entry of readdirSync(currentDir, { withFileTypes: true })) {
      if (entry.name === ".DS_Store" || entry.name === "__MACOSX") continue;
      const fullPath = path.join(currentDir, entry.name);
      const relPath = relativePrefix ? `${relativePrefix}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        walk(fullPath, relPath);
      } else if (entry.isFile()) {
        entries.set(relPath, new Uint8Array(readFileSync(fullPath)));
      }
    }
  };
  walk(rootDir, "");
  return unwrapSingleRootFolder(entries);
}

export function loadImportSource(sourcePath: string): {
  manifestData: unknown;
  files: Map<string, Uint8Array>;
  sourceType: "zip" | "directory";
} {
  const resolved = path.resolve(sourcePath);
  const stat = statSync(resolved);
  let files: Map<string, Uint8Array>;
  let sourceType: "zip" | "directory";

  if (stat.isDirectory()) {
    sourceType = "directory";
    files = collectDirectoryFiles(resolved);
  } else if (stat.isFile() && resolved.toLowerCase().endsWith(".zip")) {
    sourceType = "zip";
    files = readZipEntries(new Uint8Array(readFileSync(resolved)));
  } else {
    throw new Error(`Import source must be a .zip file or extracted directory containing manifest.json and images/: ${sourcePath}`);
  }

  const manifestBytes = files.get("manifest.json");
  if (!manifestBytes) {
    throw new Error("manifest.json was not found in the provided import source.");
  }
  let manifestData: unknown;
  try {
    manifestData = JSON.parse(Buffer.from(manifestBytes).toString("utf8")) as unknown;
  } catch (error) {
    throw new Error(`manifest.json is not valid JSON: ${error instanceof Error ? error.message : String(error)}`);
  }
  return { manifestData, files, sourceType };
}

function resolveImageEntry(
  rawFileRef: string,
  files: Map<string, Uint8Array>,
): { matchedKey: string; bytes: Uint8Array } | null {
  const clean = rawFileRef.replace(/\\/g, "/").replace(/^\.\//, "").trim();
  if (!clean || clean.includes("..") || clean.startsWith("/")) return null;

  const candidates = clean.startsWith("images/")
    ? [clean]
    : [`images/${clean}`];

  for (const candidate of candidates) {
    const direct = files.get(candidate);
    if (direct) return { matchedKey: candidate, bytes: direct };
  }
  // Case-insensitive lookup inside images/ only
  const lowerCandidates = new Set(candidates.map((c) => c.toLowerCase()));
  for (const [key, bytes] of files.entries()) {
    if (key.toLowerCase().startsWith("images/") && lowerCandidates.has(key.toLowerCase())) {
      return { matchedKey: key, bytes };
    }
  }
  return null;
}

export function validateManifestBatch(
  manifestData: unknown,
  files: Map<string, Uint8Array>,
  ownerEmail: string,
): BulkImportValidationResult {
  const owner = ownerEmail.trim().toLowerCase();
  if (!owner || !owner.includes("@")) {
    throw new Error("A valid --owner-email is required for bulk Podcast Asset imports.");
  }

  const rawList = Array.isArray(manifestData)
    ? manifestData
    : manifestData && typeof manifestData === "object" && Array.isArray((manifestData as Record<string, unknown>).assets)
      ? ((manifestData as Record<string, unknown>).assets as unknown[])
      : null;

  if (!rawList) {
    throw new Error('manifest.json must be a JSON array or an object containing an "assets" array.');
  }

  const validItems: BulkImportValidatedItem[] = [];
  const duplicateItems: BulkImportDuplicate[] = [];
  const errors: BulkImportValidationError[] = [];
  const seenHashes = new Set<string>();
  const seenKeys = new Set<string>();

  for (let index = 0; index < rawList.length; index += 1) {
    const entry = rawList[index];
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      errors.push({ index, error: "Entry must be a JSON object." });
      continue;
    }
    const obj = entry as Record<string, unknown>;
    const fileRef = String(obj.file || obj.image || obj.filename || "").trim();
    if (!fileRef) {
      errors.push({ index, error: 'Missing required "file" (or "filename") pointing to images/<name>.' });
      continue;
    }

    const rawTitle = typeof obj.title === "string" ? obj.title.trim() : "";
    const title = sanitizeAssetText(rawTitle, 180);
    if (!title || rawTitle.length > 180) {
      errors.push({ index, file: fileRef, error: "title is required and must be between 1 and 180 characters." });
      continue;
    }

    const rawCategory = obj.category;
    if (!isStrictPodcastAssetCategory(rawCategory)) {
      errors.push({
        index,
        file: fileRef,
        error: `Invalid category "${String(rawCategory ?? "")}". Expected one of: ${PODCAST_ASSET_CATEGORIES.join(", ")}.`,
      });
      continue;
    }
    const category: PodcastAssetCategory = rawCategory;

    let copyright_status: PodcastCopyrightStatus = "personal_study";
    if (obj.copyright_status !== undefined && obj.copyright_status !== "") {
      if (!isStrictCopyrightStatus(obj.copyright_status)) {
        errors.push({
          index,
          file: fileRef,
          error: `Invalid copyright_status "${String(obj.copyright_status)}". Expected one of: ${PODCAST_COPYRIGHT_STATUSES.join(", ")}.`,
        });
        continue;
      }
      copyright_status = obj.copyright_status;
    }

    const resolvedFile = resolveImageEntry(fileRef, files);
    if (!resolvedFile) {
      errors.push({ index, file: fileRef, error: `Matching image file not found in images/: "${fileRef}".` });
      continue;
    }

    const filename = safePodcastAssetFilename(resolvedFile.matchedKey.split("/").pop() || fileRef);
    const checked = validateImageUploadMeta({
      filename,
      mimeType: typeof obj.mime_type === "string" ? obj.mime_type : undefined,
      sizeBytes: resolvedFile.bytes.byteLength,
    });
    if (!checked.ok) {
      errors.push({ index, file: fileRef, error: checked.error });
      continue;
    }

    const dims = extractImageDimensions(resolvedFile.bytes);
    const sha256 = sha256Hex(resolvedFile.bytes);
    const organ_system = sanitizeAssetText(obj.organ_system, 80);
    const r2_key = buildPodcastAssetR2Key({
      organ_system,
      category,
      title,
      filename: checked.filename,
      sha256,
      mime_type: checked.mimeType,
    });

    if (seenHashes.has(sha256) || seenKeys.has(r2_key)) {
      duplicateItems.push({
        index,
        file: resolvedFile.matchedKey,
        r2_key,
        sha256,
        reason: "Duplicate SHA-256 content hash within batch",
      });
      continue;
    }
    seenHashes.add(sha256);
    seenKeys.add(r2_key);

    validItems.push({
      index,
      sourceFile: resolvedFile.matchedKey,
      filename: checked.filename,
      mime_type: checked.mimeType,
      size_bytes: resolvedFile.bytes.byteLength,
      sha256,
      short_hash: sha256.slice(0, 12),
      r2_key,
      width: dims.width,
      height: dims.height,
      bytes: resolvedFile.bytes,
      row: {
        owner_email: owner,
        r2_key,
        filename: checked.filename,
        mime_type: checked.mimeType,
        width: dims.width,
        height: dims.height,
        title,
        category,
        organ_system,
        stain_or_modality: sanitizeAssetText(obj.stain_or_modality, 80),
        primary_concepts: normalizeTagList(obj.primary_concepts),
        synonyms: normalizeTagList(obj.synonyms),
        visible_structures: normalizeTagList(obj.visible_structures),
        negative_tags: normalizeTagList(obj.negative_tags),
        caption_label: sanitizeAssetText(obj.caption_label, 140),
        exam_notes: sanitizeMultilineText(obj.exam_notes, 1600),
        copyright_status,
        verified: false,
      },
    });
  }

  return { validItems, duplicateItems, errors };
}

export async function runBulkPodcastAssetImport(options: {
  sourcePath: string;
  ownerEmail: string;
  dryRun?: boolean;
  storage?: BulkImportStorageAdapter;
  db?: BulkImportDbAdapter;
}): Promise<BulkImportReport> {
  const dryRun = options.dryRun === true;
  const { manifestData, files, sourceType } = loadImportSource(options.sourcePath);
  const { validItems, duplicateItems, errors } = validateManifestBatch(manifestData, files, options.ownerEmail);

  const report: BulkImportReport = {
    ok: errors.length === 0,
    dryRun,
    sourcePath: path.resolve(options.sourcePath),
    sourceType,
    ownerEmail: options.ownerEmail.trim().toLowerCase(),
    totalEntries: validItems.length + duplicateItems.length + errors.length,
    uploaded: 0,
    updatedMetadata: 0,
    skippedDuplicates: duplicateItems.length,
    validationErrors: errors,
    items: duplicateItems.map((dup) => ({
      file: dup.file,
      r2_key: dup.r2_key,
      title: "",
      width: null,
      height: null,
      action: "skipped_duplicate",
    })),
  };

  if (dryRun) {
    const existingKeys = options.db && validItems.length
      ? new Set((await options.db.findByR2Keys(validItems.map((item) => item.r2_key))).map((row) => row.r2_key))
      : new Set<string>();
    for (const item of validItems) {
      const exists = existingKeys.has(item.r2_key);
      if (exists) report.skippedDuplicates += 1;
      report.items.push({
        file: item.sourceFile,
        r2_key: item.r2_key,
        title: item.row.title,
        width: item.width,
        height: item.height,
        action: exists ? "dry_run_skip" : "dry_run_upload",
      });
    }
    return report;
  }

  if (!options.storage || !options.db) {
    throw new Error("Both Cloudflare R2 storage and Supabase DB adapters are required when not running with --dry-run.");
  }

  const existingRows = validItems.length
    ? await options.db.findByR2Keys(validItems.map((item) => item.r2_key))
    : [];
  const existingByKey = new Map(existingRows.map((row) => [row.r2_key, row]));

  for (const item of validItems) {
    const existing = existingByKey.get(item.r2_key);
    if (existing && existing.owner_email.toLowerCase() !== report.ownerEmail) {
      report.validationErrors.push({
        index: item.index,
        file: item.sourceFile,
        error: `R2 key ${item.r2_key} is already owned by another account.`,
      });
      report.ok = false;
      continue;
    }

    const existsInR2 = await options.storage.objectExists(item.r2_key);
    if (!existsInR2) {
      await options.storage.putObject(item.r2_key, item.bytes, item.mime_type);
      report.uploaded += 1;
    }

    if (existing) {
      // Preserve existing verified state on idempotent re-runs while updating semantic metadata cleanly.
      const updatePayload: Record<string, unknown> = { ...item.row };
      delete updatePayload.verified;
      await options.db.upsertRow(updatePayload, true);
      if (existsInR2) {
        report.skippedDuplicates += 1;
        report.updatedMetadata += 1;
      }
      report.items.push({
        file: item.sourceFile,
        r2_key: item.r2_key,
        title: item.row.title,
        width: item.width,
        height: item.height,
        action: existsInR2 ? "updated_metadata" : "uploaded",
      });
    } else {
      await options.db.upsertRow({ ...item.row, verified: false }, false);
      report.items.push({
        file: item.sourceFile,
        r2_key: item.r2_key,
        title: item.row.title,
        width: item.width,
        height: item.height,
        action: "uploaded",
      });
    }
  }

  return report;
}
