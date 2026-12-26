import { test } from "node:test";
import assert from "node:assert/strict";
import type { SupabaseClient } from "@supabase/supabase-js";
import { normalizeDraft, type Scene } from "../src/lib/studio.ts";
import {
  applyAssetToScene,
  matchCustomVideoScenesDeterministic,
  matchCustomVideoScenesWithLlm,
  normalizeCustomFillMode,
  scoreAssetForScene,
  toLegacyFootageFillMode,
  unassignedStrictManualScenes,
  type MatchableR2Asset,
} from "../src/lib/studio-custom-match.ts";
import {
  extractFilename,
  filterR2Assets,
  normalizeR2Asset,
  normalizeR2Tags,
  updateAssetMetadata,
} from "../src/lib/studio-r2.ts";

const CATALOG: MatchableR2Asset[] = [
  {
    key: "custom-clips/11111111-1111-1111-1111-111111111111-classroom_wide.mp4",
    filename: "classroom_wide.mp4",
    label: "School Classroom Lecture",
    tags: ["students", "teacher", "classroom"],
    notes: "Bright schoolroom with students taking notes",
    media_type: "video",
  },
  {
    key: "custom-clips/22222222-2222-2222-2222-222222222222-ward_intro.mp4",
    filename: "ward_intro.mp4",
    label: "Hospital Ward Intro",
    tags: ["doctor", "clinic", "hospital", "patients"],
    notes: "Calm clinical corridor with doctors on rounds",
    media_type: "video",
  },
  {
    key: "custom-clips/33333333-3333-3333-3333-333333333333-microscope_slide.jpg",
    filename: "microscope_slide.jpg",
    label: "Laboratory Microscope",
    tags: ["dna", "microscope", "specimen", "lab"],
    notes: "Close-up biomedical research bench",
    media_type: "image",
  },
];

function makeFakeDb(initialRows: Record<string, unknown>[], options?: { missingNotesColumn?: boolean }) {
  const rows = initialRows.map((row) => ({ ...row }));
  const db = {
    from(table: string) {
      assert.equal(table, "r2_assets");
      return {
        select(columns: string) {
          const failNotes = options?.missingNotesColumn && columns.includes("notes");
          return {
            limit() {
              if (failNotes) {
                return Promise.resolve({ data: null, error: { code: "PGRST204", message: "Could not find the 'notes' column of 'r2_assets' in the schema cache" } });
              }
              return Promise.resolve({ data: rows.map((r) => ({ ...r })), error: null });
            },
          };
        },
        update(patch: Record<string, unknown>) {
          return {
            eq(_col: string, id: string) {
              return {
                select(columns: string) {
                  return {
                    single() {
                      if (options?.missingNotesColumn && ("notes" in patch || columns.includes("notes"))) {
                        return Promise.resolve({ data: null, error: { code: "PGRST204", message: "Could not find the 'notes' column" } });
                      }
                      const found = rows.find((r) => r.id === id);
                      if (!found) return Promise.resolve({ data: null, error: { message: "Not found" } });
                      Object.assign(found, patch);
                      return Promise.resolve({ data: { ...found }, error: null });
                    },
                  };
                },
              };
            },
          };
        },
        upsert(record: Record<string, unknown>) {
          return {
            select(columns: string) {
              return {
                single() {
                  if (options?.missingNotesColumn && ("notes" in record || columns.includes("notes"))) {
                    return Promise.resolve({ data: null, error: { code: "PGRST204", message: "Could not find the 'notes' column" } });
                  }
                  const idx = rows.findIndex((r) => r.file_key === record.file_key);
                  const saved = { id: idx >= 0 ? rows[idx].id : "new-uuid-1", created_at: "2026-12-26T00:00:00Z", ...record };
                  if (idx >= 0) rows[idx] = saved;
                  else rows.push(saved);
                  return Promise.resolve({ data: { ...saved }, error: null });
                },
              };
            },
          };
        },
      };
    },
  };
  return { db: db as unknown as SupabaseClient, rows };
}

test("R2 metadata normalization extracts clean filename, label, media_type, tags, notes, and search filtering", () => {
  const asset = normalizeR2Asset({
    id: "asset-1",
    file_key: "custom-clips/550e8400-e29b-41d4-a716-446655440000-ward_intro.mp4",
    folder: "custom-clips",
    display_name: "Hospital Ward Intro",
    tags: ["Doctor", "clinic", "doctor", "intro"],
    notes: "Warm daylight corridor",
    size_bytes: 2_500_000,
    status: "active",
  });
  assert.equal(asset.key, asset.file_key);
  assert.equal(asset.filename, "ward_intro.mp4");
  assert.equal(asset.media_type, "video");
  assert.equal(asset.label, "Hospital Ward Intro");
  assert.deepEqual(asset.tags, ["Doctor", "clinic", "intro"]);
  assert.equal(asset.notes, "Warm daylight corridor");
  assert.equal(asset.size_bytes, 2_500_000);
  assert.equal(extractFilename("custom-clips/plain_name.webp"), "plain_name.webp");
  assert.deepEqual(normalizeR2Tags("clinic, Doctor, clinic,  intro "), ["clinic", "Doctor", "intro"]);

  const imgAsset = normalizeR2Asset({
    id: "asset-2",
    file_key: "custom-clips/lab_bench.png",
    folder: "custom-clips",
    display_name: "Lab Bench",
    tags: ["microscope"],
    size_bytes: 512_000,
    status: "active",
  });
  assert.equal(filterR2Assets([asset, imgAsset], "clinic warm").length, 1);
  assert.equal(filterR2Assets([asset, imgAsset], "clinic warm")[0].id, "asset-1");
  assert.equal(filterR2Assets([asset, imgAsset], "lab_bench").length, 1);
  assert.equal(filterR2Assets([asset, imgAsset], "lab_bench")[0].media_type, "image");
});

test("R2 metadata persistence updates label/tags/notes inline and survives pre-migration missing notes column", async () => {
  const { db } = makeFakeDb([{
    id: "row-1",
    file_key: "custom-clips/550e8400-e29b-41d4-a716-446655440000-clip.mp4",
    folder: "custom-clips",
    display_name: "clip.mp4",
    tags: [],
    notes: "",
    size_bytes: 12345,
    status: "active",
  }]);
  const updated = await updateAssetMetadata(db, { id: "row-1" }, {
    label: "Hospital Ward Intro",
    tags: ["doctor", "clinic", "intro"],
    notes: "Soft establishing shot",
  });
  assert.equal(updated.ok, true);
  assert.equal(updated.asset.label, "Hospital Ward Intro");
  assert.deepEqual(updated.asset.tags, ["doctor", "clinic", "intro"]);
  assert.equal(updated.asset.notes, "Soft establishing shot");

  const fallback = makeFakeDb([{
    id: "row-2",
    file_key: "custom-clips/legacy.jpg",
    folder: "custom-clips",
    display_name: "legacy.jpg",
    tags: [],
    size_bytes: 999,
    status: "active",
  }], { missingNotesColumn: true });
  const savedFallback = await updateAssetMetadata(fallback.db, { id: "row-2" }, {
    label: "Legacy Lab Photo",
    tags: "lab, microscope",
    notes: "Fallback note preserved",
  });
  assert.equal(savedFallback.asset.label, "Legacy Lab Photo");
  assert.deepEqual(savedFallback.asset.tags, ["lab", "microscope"]);
  assert.equal(savedFallback.asset.notes, "Fallback note preserved");

  const untracked = await updateAssetMetadata(db, { key: "custom-clips/untracked_clip.mp4", size_bytes: 4000 }, {
    label: "Untracked Clip",
    tags: ["demo"],
    notes: "Now tracked",
  });
  assert.equal(untracked.asset.key, "custom-clips/untracked_clip.mp4");
  assert.equal(untracked.asset.label, "Untracked Clip");
});

test("deterministic semantic matcher prioritizes label/tags over list order and penalizes back-to-back repeats", () => {
  const scenes: Scene[] = [
    { scene_number: 1, narration: "Doctors walk through the hospital ward checking on patients.", search_queries: ["hospital ward"] },
    { scene_number: 2, narration: "Inside the laboratory, a microscope examines DNA specimens.", search_queries: ["microscope lab"] },
    { scene_number: 3, narration: "Students listen to their teacher in a bright classroom.", search_queries: ["classroom students"] },
  ];
  const matched = matchCustomVideoScenesDeterministic(scenes, CATALOG, "smart_pixabay");
  // Notice CATALOG[0] is classroom, CATALOG[1] is hospital, CATALOG[2] is microscope — NOT in scene order!
  assert.equal(matched[0].r2_asset_key, CATALOG[1].key);
  assert.equal(matched[0].asset_match_source, "semantic_keyword");
  assert.equal(matched[1].r2_asset_key, CATALOG[2].key);
  assert.equal(matched[1].custom_image, CATALOG[2].key);
  assert.equal(matched[2].r2_asset_key, CATALOG[0].key);
  assert.equal(matched[2].custom_clip, CATALOG[0].key);

  // Recency penalty should discourage repeating the exact same clip on adjacent scenes when another asset also matches.
  const hospitalClips: MatchableR2Asset[] = [
    { key: "custom-clips/clinic_a.mp4", filename: "clinic_a.mp4", label: "Hospital Clinic A", tags: ["doctor", "clinic"], media_type: "video" },
    { key: "custom-clips/clinic_b.mp4", filename: "clinic_b.mp4", label: "Hospital Clinic B", tags: ["doctor", "clinic"], media_type: "video" },
  ];
  const scoreFirst = scoreAssetForScene(scenes[0], hospitalClips[0], { previousKey: undefined, useCount: 0, assetCount: 2 });
  const scoreRepeated = scoreAssetForScene(scenes[0], hospitalClips[0], { previousKey: hospitalClips[0].key, useCount: 1, assetCount: 2 });
  assert.ok(scoreFirst.adjustedScore > scoreRepeated.adjustedScore);
  const repeatedScenes: Scene[] = [
    { scene_number: 1, narration: "A doctor enters the hospital clinic.", search_queries: ["doctor clinic"] },
    { scene_number: 2, narration: "Another doctor reviews clinic charts.", search_queries: ["doctor clinic"] },
  ];
  const varied = matchCustomVideoScenesDeterministic(repeatedScenes, hospitalClips, "smart_pixabay");
  assert.notEqual(varied[0].r2_asset_key, varied[1].r2_asset_key);
});

test("manual-pin protection never overwrites pinned or legacy custom scenes during LLM or deterministic matching", async () => {
  const pinnedScene = applyAssetToScene(
    { scene_number: 1, narration: "A doctor walks through a hospital ward.", search_queries: ["hospital ward"] },
    CATALOG[0].key,
    "manual",
    { manualPin: true },
  );
  const legacyPinned: Scene = {
    scene_number: 2,
    narration: "A microscope studies DNA specimens.",
    search_queries: ["microscope"],
    custom_clip: CATALOG[1].key,
  };
  const unpinned: Scene = {
    scene_number: 3,
    narration: "Inside the laboratory, a microscope inspects specimens.",
    search_queries: ["laboratory microscope"],
  };

  const llmMatched = await matchCustomVideoScenesWithLlm(
    [pinnedScene, legacyPinned, unpinned],
    CATALOG,
    "smart_pixabay",
    async () => ({
      assignments: [
        { scene_number: 1, r2_asset_key: CATALOG[1].key, reason: "Should be ignored because pinned" },
        { scene_number: 2, r2_asset_key: CATALOG[2].key, reason: "Should be ignored because legacy pinned" },
        { scene_number: 3, r2_asset_key: CATALOG[2].key, reason: "Microscope matches lab narration" },
      ],
    }),
  );
  assert.equal(llmMatched[0].r2_asset_key, CATALOG[0].key);
  assert.equal(llmMatched[0].asset_match_source, "manual");
  assert.equal(llmMatched[0].asset_manual_pin, true);
  assert.equal(llmMatched[1].r2_asset_key, CATALOG[1].key);
  assert.equal(llmMatched[1].asset_match_source, "manual");
  assert.equal(llmMatched[2].r2_asset_key, CATALOG[2].key);
  assert.equal(llmMatched[2].asset_match_source, "semantic_llm");

  // Invalid LLM keys fall back cleanly to deterministic scoring.
  const fallbackMatched = await matchCustomVideoScenesWithLlm(
    [unpinned],
    CATALOG,
    "smart_pixabay",
    async () => ({ assignments: [{ scene_number: 3, r2_asset_key: "custom-clips/does-not-exist.mp4" }] }),
  );
  assert.equal(fallbackMatched[0].r2_asset_key, CATALOG[2].key);
  assert.equal(fallbackMatched[0].asset_match_source, "semantic_keyword");
});

test("all three custom_fill_mode behaviors and legacy footage_fill_mode mappings work predictably", () => {
  assert.equal(normalizeCustomFillMode(undefined, undefined), "smart_pixabay");
  assert.equal(normalizeCustomFillMode(undefined, "auto_fill_shortage"), "smart_pixabay");
  assert.equal(normalizeCustomFillMode(undefined, "augment_scenes"), "smart_pixabay");
  assert.equal(normalizeCustomFillMode(undefined, "custom_only"), "custom_only_cycle");
  assert.equal(normalizeCustomFillMode("strict_manual", "auto_fill_shortage"), "strict_manual");
  assert.equal(toLegacyFootageFillMode("smart_pixabay"), "auto_fill_shortage");
  assert.equal(toLegacyFootageFillMode("custom_only_cycle"), "custom_only");
  assert.equal(toLegacyFootageFillMode("strict_manual"), "custom_only");

  const scarceCatalog = CATALOG.slice(1, 3); // 2 clips: hospital + microscope
  const fiveScenes: Scene[] = [
    { scene_number: 1, narration: "Doctors visit the hospital ward.", search_queries: ["hospital"] },
    { scene_number: 2, narration: "Volcanic lava erupts under a night sky.", search_queries: ["volcano lava"] },
    { scene_number: 3, narration: "A laboratory microscope inspects DNA.", search_queries: ["microscope"] },
    { scene_number: 4, narration: "Deep ocean coral reefs glow underwater.", search_queries: ["coral reef"] },
    { scene_number: 5, narration: "Mountain climbers cross a snowy glacier.", search_queries: ["snow glacier"] },
  ];

  // 1. smart_pixabay: matches scenes 1 & 3, fills unmatched 2, 4, 5 with pixabay_fallback
  const smart = matchCustomVideoScenesDeterministic(fiveScenes, scarceCatalog, "smart_pixabay");
  assert.equal(smart[0].r2_asset_key, scarceCatalog[0].key);
  assert.equal(smart[1].r2_asset_key, undefined);
  assert.equal(smart[1].asset_match_source, "pixabay_fallback");
  assert.equal(smart[2].r2_asset_key, scarceCatalog[1].key);
  assert.equal(smart[3].asset_match_source, "pixabay_fallback");
  assert.equal(smart[4].asset_match_source, "pixabay_fallback");

  // 2. custom_only_cycle: assigns all 5 scenes using ONLY the 2 R2 clips, zero Pixabay, no adjacent repeats
  const cycled = matchCustomVideoScenesDeterministic(fiveScenes, scarceCatalog, "custom_only_cycle");
  assert.ok(cycled.every((scene) => !!scene.r2_asset_key && scene.asset_match_source !== "pixabay_fallback"));
  for (let i = 1; i < cycled.length; i++) {
    assert.notEqual(cycled[i].r2_asset_key, cycled[i - 1].r2_asset_key);
  }
  assert.ok(cycled.some((scene) => scene.asset_match_source === "custom_cycle"));

  // 3. strict_manual: never auto-assigns unassigned scenes; reports exact unassigned scene numbers
  const strictInput: Scene[] = [
    applyAssetToScene(fiveScenes[0], scarceCatalog[0].key, "manual", { manualPin: true }),
    fiveScenes[1],
    fiveScenes[2],
  ];
  const strict = matchCustomVideoScenesDeterministic(strictInput, scarceCatalog, "strict_manual");
  assert.equal(strict[0].r2_asset_key, scarceCatalog[0].key);
  assert.equal(strict[1].r2_asset_key, undefined);
  assert.equal(strict[2].r2_asset_key, undefined);
  assert.deepEqual(unassignedStrictManualScenes(strict), [2, 3]);

  // normalizeDraft preserves custom_fill_mode and legacy mapping
  const legacyDraft = normalizeDraft({
    custom_creation: true,
    footage_fill_mode: "custom_only",
    scenes: [{ narration: "Scene one.", r2_asset_key: scarceCatalog[0].key, asset_match_source: "semantic_llm" }],
  });
  assert.equal(legacyDraft.custom_fill_mode, "custom_only_cycle");
  assert.equal(legacyDraft.scenes[0].r2_asset_key, scarceCatalog[0].key);
  assert.equal(legacyDraft.scenes[0].custom_clip, scarceCatalog[0].key);
  assert.equal(legacyDraft.scenes[0].asset_match_source, "semantic_llm");
});
