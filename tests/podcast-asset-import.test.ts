import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { deflateRawSync } from "node:zlib";
import {
  buildPodcastAssetR2Key,
  readZipEntries,
  runBulkPodcastAssetImport,
  sha256Hex,
  validateManifestBatch,
  type BulkImportDbAdapter,
  type BulkImportStorageAdapter,
} from "../src/lib/podcast-asset-import.ts";
import { normalizeDraft } from "../src/lib/studio.ts";
import { scriptPayload } from "../src/lib/studio-server.ts";

function makeMinimalPng(width: number, height: number, seedByte = 1): Uint8Array {
  const bytes = new Uint8Array(32);
  bytes.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 0);
  const view = new DataView(bytes.buffer);
  view.setUint32(16, width, false);
  view.setUint32(20, height, false);
  bytes[28] = seedByte;
  return bytes;
}

function crc32(buf: Buffer): number {
  let crc = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    crc ^= buf[i];
    for (let j = 0; j < 8; j += 1) {
      crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
    }
  }
  return (crc ^ 0xffffffff) >>> 0;
}

/** Build a valid standard ZIP buffer (supporting Store=0 and Deflate=8) for testing. */
function buildZipBuffer(entries: { name: string; data: Uint8Array; deflate?: boolean }[]): Buffer {
  const localParts: Buffer[] = [];
  const centralParts: Buffer[] = [];
  let offset = 0;

  for (const entry of entries) {
    const nameBuf = Buffer.from(entry.name, "utf8");
    const rawBuf = Buffer.from(entry.data);
    const method = entry.deflate ? 8 : 0;
    const compBuf = entry.deflate ? deflateRawSync(rawBuf) : rawBuf;
    const crc = crc32(rawBuf);

    const local = Buffer.alloc(30 + nameBuf.length);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0, 6);
    local.writeUInt16LE(method, 8);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(compBuf.length, 18);
    local.writeUInt32LE(rawBuf.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    local.writeUInt16LE(0, 28);
    nameBuf.copy(local, 30);
    localParts.push(local, compBuf);

    const central = Buffer.alloc(46 + nameBuf.length);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0, 8);
    central.writeUInt16LE(method, 10);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(compBuf.length, 20);
    central.writeUInt32LE(rawBuf.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE(offset, 42);
    nameBuf.copy(central, 46);
    centralParts.push(central);

    offset += local.length + compBuf.length;
  }

  const centralDir = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralDir.length, 12);
  eocd.writeUInt32LE(offset, 16);

  return Buffer.concat([...localParts, centralDir, eocd]);
}

test("bulk importer validates schema strictly, rejects bad enums/missing files, and builds structured SHA-256 R2 keys", () => {
  const slidePng = makeMinimalPng(1600, 900, 7);
  const hash = sha256Hex(slidePng);
  const files = new Map<string, Uint8Array>([["images/trachea.png", slidePng]]);

  const key = buildPodcastAssetR2Key({
    organ_system: "Respiratory System",
    category: "histology_slide",
    title: "Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",
    filename: "trachea.png",
    sha256: hash,
    mime_type: "image/png",
  });
  assert.ok(key.startsWith("podcast-assets/respiratory-system/histology_slide/"));
  assert.ok(key.endsWith(`-${hash.slice(0, 12)}.png`));

  const result = validateManifestBatch(
    {
      assets: [
        {
          file: "trachea.png",
          title: "Trachea Pseudostratified Epithelium (H&E)",
          category: "histology_slide",
          organ_system: "Respiratory",
          stain_or_modality: "H&E",
          primary_concepts: ["Pseudostratified Ciliated Columnar Epithelium", "Trachea"],
          synonyms: ["Respiratory Epithelium", "PCCE"],
          visible_structures: ["Cilia", "Goblet Cells"],
          negative_tags: ["Stratified Squamous", "Simple Columnar"],
          caption_label: "Trachea — Respiratory Epithelium",
          copyright_status: "personal_study",
          verified: true, // MUST be forced to false by bulk importer
        },
        {
          file: "trachea.png", // duplicate SHA-256 within batch
          title: "Trachea Duplicate",
          category: "histology_slide",
          organ_system: "Respiratory",
        },
        {
          file: "trachea.png",
          title: "Invalid Category Asset",
          category: "not_a_category",
        },
        {
          file: "trachea.png",
          title: "Invalid Copyright Asset",
          category: "diagram",
          copyright_status: "stolen",
        },
        {
          file: "missing-slide.png",
          title: "Missing File Slide",
          category: "histology_slide",
        },
      ],
    },
    files,
    "Owner@LenxiQ.test",
  );

  assert.equal(result.validItems.length, 1);
  assert.equal(result.duplicateItems.length, 1);
  assert.equal(result.errors.length, 3);
  assert.equal(result.validItems[0].width, 1600);
  assert.equal(result.validItems[0].height, 900);
  assert.equal(result.validItems[0].row.verified, false, "Bulk importer must always default verified=false");
  assert.equal(result.validItems[0].row.owner_email, "owner@lenxiq.test");
  assert.deepEqual(result.validItems[0].row.negative_tags, ["stratified squamous", "simple columnar"]);
});

test("bulk importer reads .zip (Store + Deflate) & folder sources, deduplicates re-runs, and honors --dry-run", async () => {
  const workDir = mkdtempSync(path.join(tmpdir(), "lenxiq-bulk-import-"));
  try {
    const imgA = makeMinimalPng(1280, 720, 11);
    const imgB = makeMinimalPng(1080, 1080, 22);
    const manifest = {
      assets: [
        {
          file: "images/trachea.png",
          title: "Trachea H&E Slide",
          category: "histology_slide",
          organ_system: "Respiratory",
          primary_concepts: ["pseudostratified ciliated columnar epithelium"],
          negative_tags: ["stratified squamous"],
        },
        {
          file: "heart_model.png",
          title: "Mitral Valve 3D Model",
          category: "anatomy_model",
          organ_system: "Cardiovascular",
          primary_concepts: ["mitral valve", "left atrioventricular valve"],
          negative_tags: ["tricuspid valve"],
          copyright_status: "original",
        },
      ],
    };

    // Build a ZIP with top-level wrapper folder + mixed Store/Deflate compression
    const zipPath = path.join(workDir, "lecture-pack.zip");
    const zipBuf = buildZipBuffer([
      { name: "pack/manifest.json", data: Buffer.from(JSON.stringify(manifest), "utf8"), deflate: true },
      { name: "pack/images/trachea.png", data: imgA, deflate: false },
      { name: "pack/images/heart_model.png", data: imgB, deflate: true },
    ]);
    writeFileSync(zipPath, zipBuf);

    // Also test readZipEntries rejects Zip-Slip paths
    const maliciousZip = buildZipBuffer([{ name: "../escape.png", data: imgA }]);
    assert.throws(() => readZipEntries(maliciousZip), /Unsafe archive path/i);

    // 1. Dry run on ZIP must perform zero R2 or DB writes
    const dryReport = await runBulkPodcastAssetImport({
      sourcePath: zipPath,
      ownerEmail: "owner@lenxiq.test",
      dryRun: true,
    });
    assert.equal(dryReport.ok, true);
    assert.equal(dryReport.sourceType, "zip");
    assert.equal(dryReport.dryRun, true);
    assert.equal(dryReport.uploaded, 0);
    assert.equal(dryReport.items.length, 2);
    assert.ok(dryReport.items.every((item) => item.action === "dry_run_upload"));

    // 2. Live run uploads ONLY to R2 adapter and inserts verified=false rows
    const r2Objects = new Map<string, { bytes: Uint8Array; contentType: string }>();
    const dbRows = new Map<string, Record<string, unknown>>();
    const storage: BulkImportStorageAdapter = {
      async objectExists(key) { return r2Objects.has(key); },
      async putObject(key, bytes, contentType) { r2Objects.set(key, { bytes, contentType }); },
    };
    const db: BulkImportDbAdapter = {
      async findByR2Keys(keys) {
        return keys
          .filter((k) => dbRows.has(k))
          .map((k) => ({
            r2_key: k,
            owner_email: String(dbRows.get(k)!.owner_email),
            verified: Boolean(dbRows.get(k)!.verified),
          }));
      },
      async upsertRow(row, isExisting) {
        const key = String(row.r2_key);
        if (isExisting && dbRows.has(key)) {
          dbRows.set(key, { ...dbRows.get(key)!, ...row });
        } else {
          dbRows.set(key, { ...row });
        }
      },
    };

    const firstRun = await runBulkPodcastAssetImport({
      sourcePath: zipPath,
      ownerEmail: "owner@lenxiq.test",
      dryRun: false,
      storage,
      db,
    });
    assert.equal(firstRun.ok, true);
    assert.equal(firstRun.uploaded, 2);
    assert.equal(firstRun.skippedDuplicates, 0);
    assert.equal(r2Objects.size, 2);
    for (const row of dbRows.values()) {
      assert.equal(row.verified, false);
    }

    // Mark one row verified manually, then re-run from an extracted directory:
    // Must skip R2 re-upload (0 new uploads) AND preserve verified=true!
    const firstKey = Array.from(dbRows.keys())[0];
    dbRows.get(firstKey)!.verified = true;

    const extractedDir = path.join(workDir, "extracted");
    mkdirSync(path.join(extractedDir, "images"), { recursive: true });
    writeFileSync(path.join(extractedDir, "manifest.json"), JSON.stringify(manifest));
    writeFileSync(path.join(extractedDir, "images", "trachea.png"), imgA);
    writeFileSync(path.join(extractedDir, "images", "heart_model.png"), imgB);

    const secondRun = await runBulkPodcastAssetImport({
      sourcePath: extractedDir,
      ownerEmail: "owner@lenxiq.test",
      dryRun: false,
      storage,
      db,
    });
    assert.equal(secondRun.ok, true);
    assert.equal(secondRun.sourceType, "directory");
    assert.equal(secondRun.uploaded, 0);
    assert.equal(secondRun.skippedDuplicates, 2);
    assert.equal(secondRun.updatedMetadata, 2);
    assert.equal(r2Objects.size, 2);
    assert.equal(dbRows.get(firstKey)!.verified, true, "Idempotent re-import must preserve already-verified status");
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("Podcast Phase 2 Draft normalization & scriptPayload round-trip Kokoro voices, cutaway mode, display mode, and turns", () => {
  const draft = normalizeDraft({
    title: "Respiratory Epithelium Podcast",
    description: "Deep dive on tracheal histology.",
    format: "16:9",
    duration_seconds: 180,
    podcast_mode: true,
    host_a_voice: "bm_george",
    host_b_voice: "bf_emma",
    podcast_cutaway_mode: "verified_only",
    podcast_display_mode: "detail_pip",
    podcast_script_mode: "dual_kokoro",
    podcast_turns: [
      { speaker: "host_a", text: "Let us inspect the trachea slide.", asset_cue: "Trachea H&E", display_mode: "showcase_panel" },
      { speaker: "host_b", text: "Notice the apical cilia and goblet cells." },
    ],
    scenes: [{ scene_number: 1, narration: "HOST_A: Let us inspect the trachea slide.", search_queries: ["trachea"] }],
  });

  assert.equal(draft.host_a_voice, "bm_george");
  assert.equal(draft.host_b_voice, "bf_emma");
  assert.equal(draft.podcast_cutaway_mode, "verified_only");
  assert.equal(draft.podcast_display_mode, "detail_pip");
  assert.equal(draft.podcast_script_mode, "dual_kokoro");
  assert.equal(draft.show_captions, true);
  assert.equal(draft.podcast_turns?.length, 2);

  const payload = scriptPayload(draft);
  assert.equal(payload.metadata.host_a_voice, "bm_george");
  assert.equal(payload.metadata.host_b_voice, "bf_emma");
  assert.equal(payload.metadata.podcast_cutaway_mode, "verified_only");
  assert.equal(payload.metadata.podcast_display_mode, "detail_pip");
  assert.equal(payload.metadata.podcast_script_mode, "dual_kokoro");
});
