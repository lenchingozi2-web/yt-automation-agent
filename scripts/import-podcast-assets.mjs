#!/usr/bin/env node
/**
 * Deterministic Bulk Podcast Asset Importer (Zero LLM calls).
 *
 * Usage:
 *   node scripts/import-podcast-assets.mjs <batch.zip|folder> --owner-email <email> [--dry-run] [--json]
 *
 * Uploads validated images ONLY to Cloudflare R2 under:
 *   podcast-assets/<organ_system_slug>/<category>/<slug>-<shortHash>.<ext>
 * and upserts metadata rows into Supabase public.podcast_visual_assets with verified=false.
 */
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import process from "node:process";
import { HeadObjectCommand, PutObjectCommand, S3Client } from "@aws-sdk/client-s3";
import { createClient } from "@supabase/supabase-js";
import { runBulkPodcastAssetImport } from "../src/lib/podcast-asset-import.ts";

function loadDotEnvIfPresent() {
  for (const filename of [".env.local", ".env"]) {
    const filePath = path.resolve(process.cwd(), filename);
    if (!existsSync(filePath)) continue;
    const raw = readFileSync(filePath, "utf8");
    for (const line of raw.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      const eq = trimmed.indexOf("=");
      if (eq <= 0) continue;
      const key = trimmed.slice(0, eq).trim();
      let val = trimmed.slice(eq + 1).trim();
      if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
        val = val.slice(1, -1);
      }
      if (!(key in process.env)) process.env[key] = val;
    }
  }
}

function printUsage() {
  console.log([
    "Usage:",
    "  node scripts/import-podcast-assets.mjs <path-to-zip-or-folder> --owner-email <email> [--dry-run] [--json]",
    "",
    "Environment variables (required when not using --dry-run):",
    "  CLOUDFLARE_R2_ACCOUNT_ID, CLOUDFLARE_R2_ACCESS_KEY_ID, CLOUDFLARE_R2_SECRET_ACCESS_KEY, CLOUDFLARE_R2_BUCKET_NAME",
    "  NEXT_PUBLIC_SUPABASE_URL (or SUPABASE_URL), SUPABASE_SERVICE_ROLE_KEY (or SUPABASE_SECRET_KEY)",
    "  STUDIO_OWNER_EMAIL (optional fallback for --owner-email)",
  ].join("\n"));
}

function parseArgs(argv) {
  let sourcePath = "";
  let ownerEmail = "";
  let dryRun = false;
  let asJson = false;
  let help = false;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      help = true;
    } else if (arg === "--dry-run") {
      dryRun = true;
    } else if (arg === "--json") {
      asJson = true;
    } else if (arg === "--owner-email" && argv[i + 1]) {
      ownerEmail = argv[++i];
    } else if (arg.startsWith("--owner-email=")) {
      ownerEmail = arg.slice("--owner-email=".length);
    } else if (!arg.startsWith("-") && !sourcePath) {
      sourcePath = arg;
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }
  return { sourcePath, ownerEmail, dryRun, asJson, help };
}

function buildAdapters() {
  const accountId = (process.env.CLOUDFLARE_R2_ACCOUNT_ID || "").trim();
  const accessKeyId = (process.env.CLOUDFLARE_R2_ACCESS_KEY_ID || "").trim();
  const secretAccessKey = (process.env.CLOUDFLARE_R2_SECRET_ACCESS_KEY || "").trim();
  const bucket = (process.env.CLOUDFLARE_R2_BUCKET_NAME || "").trim();
  if (!accountId || !accessKeyId || !secretAccessKey || !bucket) {
    throw new Error("Missing Cloudflare R2 credentials (CLOUDFLARE_R2_ACCOUNT_ID, CLOUDFLARE_R2_ACCESS_KEY_ID, CLOUDFLARE_R2_SECRET_ACCESS_KEY, CLOUDFLARE_R2_BUCKET_NAME).");
  }

  const supabaseUrl = (process.env.NEXT_PUBLIC_SUPABASE_URL || process.env.SUPABASE_URL || "").trim();
  const serviceKey = (process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_SECRET_KEY || "").trim();
  if (!supabaseUrl || !serviceKey) {
    throw new Error("Missing Supabase credentials (NEXT_PUBLIC_SUPABASE_URL / SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY).");
  }

  const s3 = new S3Client({
    region: "auto",
    endpoint: `https://${accountId}.r2.cloudflarestorage.com`,
    credentials: { accessKeyId, secretAccessKey },
  });

  const db = createClient(supabaseUrl, serviceKey, {
    auth: { autoRefreshToken: false, persistSession: false },
  });

  const storageAdapter = {
    async objectExists(key) {
      try {
        await s3.send(new HeadObjectCommand({ Bucket: bucket, Key: key }));
        return true;
      } catch {
        return false;
      }
    },
    async putObject(key, bytes, contentType) {
      await s3.send(
        new PutObjectCommand({
          Bucket: bucket,
          Key: key,
          Body: Buffer.from(bytes),
          ContentLength: bytes.byteLength,
          ContentType: contentType,
        }),
      );
    },
  };

  const dbAdapter = {
    async findByR2Keys(keys) {
      if (!keys.length) return [];
      const rows = [];
      const chunkSize = 50;
      for (let i = 0; i < keys.length; i += chunkSize) {
        const chunk = keys.slice(i, i + chunkSize);
        const { data, error } = await db
          .from("podcast_visual_assets")
          .select("r2_key,owner_email,verified")
          .in("r2_key", chunk);
        if (error) {
          throw new Error(`Supabase lookup failed: ${error.message || error.code || JSON.stringify(error)}`);
        }
        if (data?.length) rows.push(...data);
      }
      return rows;
    },
    async upsertRow(row, isExisting) {
      if (isExisting) {
        const { error } = await db
          .from("podcast_visual_assets")
          .update(row)
          .eq("r2_key", row.r2_key)
          .eq("owner_email", row.owner_email);
        if (error) {
          throw new Error(`Supabase update failed for ${row.r2_key}: ${error.message || error.code || JSON.stringify(error)}`);
        }
        return;
      }
      const { error } = await db
        .from("podcast_visual_assets")
        .upsert(row, { onConflict: "r2_key" });
      if (error) {
        throw new Error(`Supabase upsert failed for ${row.r2_key}: ${error.message || error.code || JSON.stringify(error)}`);
      }
    },
  };

  return { storageAdapter, dbAdapter };
}

async function main() {
  loadDotEnvIfPresent();
  const args = parseArgs(process.argv.slice(2));
  if (args.help || !args.sourcePath) {
    printUsage();
    process.exit(args.help ? 0 : 1);
  }
  const ownerEmail =
    args.ownerEmail.trim() ||
    (process.env.STUDIO_OWNER_EMAIL || process.env.STUDIO_ALLOWED_EMAILS || "").split(/[,;]/)[0]?.trim() ||
    "";
  if (!ownerEmail) {
    throw new Error("Pass --owner-email <email> or set STUDIO_OWNER_EMAIL.");
  }

  let storage;
  let db;
  if (!args.dryRun) {
    const built = buildAdapters();
    storage = built.storageAdapter;
    db = built.dbAdapter;
  }

  const report = await runBulkPodcastAssetImport({
    sourcePath: args.sourcePath,
    ownerEmail,
    dryRun: args.dryRun,
    storage,
    db,
  });

  if (args.asJson) {
    console.log(JSON.stringify(report, null, 2));
  } else {
    console.log(`\nPodcast Asset Bulk Import (${report.dryRun ? "DRY RUN" : "LIVE"})`);
    console.log(`  Source:            ${report.sourcePath} (${report.sourceType})`);
    console.log(`  Owner:             ${report.ownerEmail}`);
    console.log(`  Total entries:     ${report.totalEntries}`);
    console.log(`  Uploaded to R2:    ${report.uploaded}`);
    console.log(`  Metadata updated:  ${report.updatedMetadata}`);
    console.log(`  Skipped dupes:     ${report.skippedDuplicates}`);
    console.log(`  Validation errors: ${report.validationErrors.length}`);
    for (const item of report.items.slice(0, 25)) {
      const dims = item.width && item.height ? `${item.width}x${item.height}` : "unknown-dims";
      console.log(`  [${item.action}] ${item.r2_key} (${dims})${item.title ? ` — ${item.title}` : ""}`);
    }
    if (report.items.length > 25) {
      console.log(`  ... and ${report.items.length - 25} more items`);
    }
    if (report.validationErrors.length) {
      console.log("\nValidation errors:");
      for (const err of report.validationErrors) {
        console.log(`  - Entry #${err.index}${err.file ? ` (${err.file})` : ""}: ${err.error}`);
      }
    }
  }

  if (!report.ok) process.exit(2);
}

main().catch((error) => {
  console.error(`[import-podcast-assets] ${error instanceof Error ? error.message : String(error)}`);
  process.exit(1);
});
