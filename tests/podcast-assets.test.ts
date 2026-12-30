import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  PODCAST_ASSET_MAX_BYTES,
  evaluatePodcastAssetMatch,
  extractImageDimensions,
  filterPodcastAssetsForVault,
  isValidPodcastAssetKey,
  matchPodcastAssets,
  normalizePodcastVisualAsset,
  normalizeTagList,
  parseAutoLabelResponse,
  validateImageUploadMeta,
  validatePodcastAssetCreate,
  validatePodcastAssetPatch,
  type PodcastVisualAsset,
} from "../src/lib/podcast-assets.ts";
import {
  assertPodcastAssetOwner,
  autoLabelPodcastAssetImage,
} from "../src/lib/podcast-assets-server.ts";
import { presignR2GetUrl } from "../src/lib/studio-download-core.ts";
import { statusFor, studioContext } from "../src/lib/studio-server.ts";

function makeAsset(overrides: Partial<PodcastVisualAsset> = {}): PodcastVisualAsset {
  return normalizePodcastVisualAsset({
    id: "11111111-1111-4111-8111-111111111111",
    owner_email: "owner@lenxiq.test",
    r2_key: "podcast-assets/11111111-trachea-he.png",
    filename: "trachea-he.png",
    mime_type: "image/png",
    width: 1280,
    height: 720,
    title: "Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",
    category: "histology_slide",
    organ_system: "Respiratory",
    stain_or_modality: "H&E",
    primary_concepts: ["pseudostratified ciliated columnar epithelium", "trachea histology"],
    synonyms: ["respiratory epithelium", "pcce"],
    visible_structures: ["cilia", "goblet cells", "basement membrane", "lamina propria"],
    negative_tags: ["stratified squamous", "simple columnar epithelium", "transitional epithelium"],
    caption_label: "Trachea — Respiratory Epithelium (H&E)",
    exam_notes: "All cells touch the basement membrane, but nuclei sit at different heights giving a false layered look.",
    copyright_status: "personal_study",
    verified: true,
    usage_count: 0,
    created_at: "2026-12-29T12:00:00Z",
    updated_at: "2026-12-29T12:00:00Z",
    ...overrides,
  });
}

test("semantic matcher matches verified slides and strictly rejects negative_tags look-alikes", () => {
  const tracheaSlide = makeAsset();
  const esophagusSlide = makeAsset({
    id: "22222222-2222-4222-8222-222222222222",
    r2_key: "podcast-assets/22222222-esophagus-he.png",
    filename: "esophagus-he.png",
    title: "Non-Keratinized Stratified Squamous Epithelium (Esophagus, H&E)",
    organ_system: "Gastrointestinal",
    primary_concepts: ["stratified squamous epithelium", "esophagus histology"],
    synonyms: ["non-keratinized stratified squamous"],
    visible_structures: ["basal layer", "flattened apical squamous cells", "basement membrane"],
    negative_tags: ["pseudostratified", "respiratory epithelium", "cilia"],
  });

  // Positive match for trachea respiratory epithelium beat
  const respiratoryMatches = matchPodcastAssets(
    "In the trachea, pseudostratified ciliated columnar epithelium sweeps mucus upward with cilia and goblet cells.",
    [tracheaSlide, esophagusSlide],
    { verifiedOnly: true },
  );
  assert.equal(respiratoryMatches.length, 1);
  assert.equal(respiratoryMatches[0].asset.id, tracheaSlide.id);
  assert.ok(respiratoryMatches[0].score >= 60);
  assert.ok(respiratoryMatches[0].matchedFields.includes("primary_concepts"));

  // Strict negative_tag rejection: beat discusses stratified squamous (even while mentioning epithelium & basement membrane!)
  const evalTracheaOnSquamous = evaluatePodcastAssetMatch(
    "Unlike respiratory airways, the esophagus uses stratified squamous epithelium over a basement membrane.",
    tracheaSlide,
    { verifiedOnly: true },
  );
  assert.equal(evalTracheaOnSquamous.eligible, false);
  assert.equal(evalTracheaOnSquamous.rejectedReason, "negative_tag");
  assert.equal(evalTracheaOnSquamous.rejectedByNegativeTag, "stratified squamous");
  assert.equal(evalTracheaOnSquamous.score, 0);

  const squamousMatches = matchPodcastAssets(
    "The esophagus is lined by non-keratinized stratified squamous epithelium with flattened apical squamous cells.",
    [tracheaSlide, esophagusSlide],
    { verifiedOnly: true },
  );
  assert.equal(squamousMatches.length, 1);
  assert.equal(squamousMatches[0].asset.id, esophagusSlide.id);
});

test("semantic matcher excludes unverified assets when verifiedOnly is true and honors excludeRestricted", () => {
  const unverifiedSlide = makeAsset({ verified: false });
  const restrictedSlide = makeAsset({
    id: "33333333-3333-4333-8333-333333333333",
    verified: true,
    copyright_status: "restricted",
  });

  const strict = matchPodcastAssets("pseudostratified ciliated columnar epithelium in trachea", [unverifiedSlide], {
    verifiedOnly: true,
  });
  assert.equal(strict.length, 0);

  const relaxed = matchPodcastAssets("pseudostratified ciliated columnar epithelium in trachea", [unverifiedSlide], {
    verifiedOnly: false,
  });
  assert.equal(relaxed.length, 1);

  const publicSafe = matchPodcastAssets("pseudostratified ciliated columnar epithelium in trachea", [restrictedSlide], {
    verifiedOnly: true,
    excludeRestricted: true,
  });
  assert.equal(publicSafe.length, 0);

  const vaultFiltered = filterPodcastAssetsForVault([makeAsset(), unverifiedSlide], {
    verified: "unverified",
    category: "histology_slide",
    query: "goblet",
  });
  assert.equal(vaultFiltered.length, 1);
  assert.equal(vaultFiltered[0].verified, false);
});

test("normalization, validation, R2 key guardrails, and PNG/JPEG dimension extraction", () => {
  assert.deepEqual(
    normalizeTagList(["  Goblet Cells ", "goblet cells", "CILIA\n", "<script>Basal   Cell</script>", ""]),
    ["goblet cells", "cilia", "script basal cell /script"],
  );
  assert.deepEqual(normalizeTagList("Trachea, H&E; trachea\nGoblet Cells"), ["trachea", "h&e", "goblet cells"]);

  assert.equal(isValidPodcastAssetKey("podcast-assets/1234-trachea_slide.png"), true);
  assert.equal(isValidPodcastAssetKey("podcast-assets/sub/model.webp"), true);
  assert.equal(isValidPodcastAssetKey("custom-clips/slide.png"), false);
  assert.equal(isValidPodcastAssetKey("podcast-assets/../avatars/host.png"), false);
  assert.equal(isValidPodcastAssetKey("podcast-assets/slide.svg"), false);

  const validImg = validateImageUploadMeta({ filename: "Trachea Slide.PNG", mimeType: "image/png", sizeBytes: 1024 });
  assert.equal(validImg.ok, true);
  if (validImg.ok) assert.equal(validImg.mimeType, "image/png");

  const badMime = validateImageUploadMeta({ filename: "notes.pdf", mimeType: "application/pdf", sizeBytes: 1024 });
  assert.equal(badMime.ok, false);
  if (!badMime.ok) assert.equal(badMime.status, 415);

  const tooBig = validateImageUploadMeta({ filename: "huge.jpg", mimeType: "image/jpeg", sizeBytes: PODCAST_ASSET_MAX_BYTES + 1 });
  assert.equal(tooBig.ok, false);
  if (!tooBig.ok) assert.equal(tooBig.status, 413);

  // Minimal PNG header (1280x720)
  const pngBytes = new Uint8Array(24);
  pngBytes.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 0);
  const pngView = new DataView(pngBytes.buffer);
  pngView.setUint32(16, 1280, false);
  pngView.setUint32(20, 720, false);
  assert.deepEqual(extractImageDimensions(pngBytes), { width: 1280, height: 720 });

  // Minimal JPEG SOF0 header (800x600)
  const jpgBytes = new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0x00, 0x0b, 0x08, 0x02, 0x58, 0x03, 0x20, 0x03, 0x01, 0x11, 0x00, 0xff, 0xd9]);
  assert.deepEqual(extractImageDimensions(jpgBytes), { width: 800, height: 600 });

  const createBadCat = validatePodcastAssetCreate(
    { title: "Heart Valve", category: "invalid_category" },
    { owner_email: "owner@lenxiq.test", r2_key: "podcast-assets/a.png", filename: "a.png", mime_type: "image/png" },
  );
  assert.equal(createBadCat.ok, false);

  const patchBlankTitle = validatePodcastAssetPatch({ title: "   " });
  assert.equal(patchBlankTitle.ok, false);

  const patchValid = validatePodcastAssetPatch({
    title: "Mitral Valve 3D Model",
    category: "anatomy_model",
    negative_tags: ["Tricuspid Valve", "tricuspid valve"],
    verified: true,
  });
  assert.equal(patchValid.ok, true);
  if (patchValid.ok) {
    assert.deepEqual(patchValid.patch.negative_tags, ["tricuspid valve"]);
    assert.equal(patchValid.patch.verified, true);
  }
});

test("parseAutoLabelResponse handles fenced JSON, falls back safely, and NEVER auto-sets verified=true", () => {
  const fenced = [
    "Here is the semantic breakdown:",
    "```json",
    JSON.stringify({
      title: "Cardiac Muscle Intercalated Discs (H&E)",
      category: "histology_slide",
      organ_system: "Cardiovascular",
      stain_or_modality: "H&E",
      primary_concepts: ["Cardiac Muscle", "Intercalated Discs", "cardiac muscle"],
      synonyms: "myocardium, cardiomyocytes",
      visible_structures: ["Central nuclei", "Branching fibers", "Striations"],
      negative_tags: ["Skeletal Muscle", "Smooth Muscle"],
      caption_label: "Cardiac Muscle — Intercalated Discs (H&E)",
      exam_notes: "Central single nucleus + branching fibers + intercalated discs distinguish cardiac from skeletal muscle.",
      verified: true, // MUST be stripped/forced to false
    }),
    "```",
  ].join("\n");

  const draft = parseAutoLabelResponse(fenced, "heart.png");
  assert.equal(draft.title, "Cardiac Muscle Intercalated Discs (H&E)");
  assert.equal(draft.category, "histology_slide");
  assert.deepEqual(draft.primary_concepts, ["cardiac muscle", "intercalated discs"]);
  assert.deepEqual(draft.synonyms, ["myocardium", "cardiomyocytes"]);
  assert.deepEqual(draft.negative_tags, ["skeletal muscle", "smooth muscle"]);
  assert.equal(draft.verified, false, "Auto-label draft must NEVER auto-set verified=true");

  assert.throws(() => parseAutoLabelResponse("not json at all"), /valid JSON/i);
});

test("autoLabelPodcastAssetImage retries across Gemini models on 429 and rejects cleanly when unconfigured or all fail", async () => {
  const prevKey = process.env.GEMINI_API_KEY;
  const prevGoogle = process.env.GOOGLE_API_KEY;
  const prevGenAi = process.env.GOOGLE_GENERATIVE_AI_API_KEY;
  try {
    process.env.GEMINI_API_KEY = "";
    process.env.GOOGLE_API_KEY = "";
    process.env.GOOGLE_GENERATIVE_AI_API_KEY = "";
    await assert.rejects(
      () => autoLabelPodcastAssetImage({ bytes: new Uint8Array([1, 2, 3]), mimeType: "image/png" }),
      (err: unknown) => statusFor(err) === 503,
    );

    process.env.GEMINI_API_KEY = "test-gemini-key";
    let calls = 0;
    const mockFetch: typeof fetch = async () => {
      calls += 1;
      if (calls === 1) {
        return new Response(JSON.stringify({ error: { message: "Rate limited" } }), { status: 429 });
      }
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  {
                    text: JSON.stringify({
                      title: "Renal Glomerulus & Bowman's Capsule (PAS)",
                      category: "histology_slide",
                      organ_system: "Renal",
                      stain_or_modality: "PAS",
                      primary_concepts: ["glomerulus", "bowman's capsule"],
                      synonyms: ["renal corpuscle"],
                      visible_structures: ["podocytes", "juxtaglomerular apparatus"],
                      negative_tags: ["distal convoluted tubule", "loop of henle"],
                      caption_label: "Renal Corpuscle (PAS)",
                      exam_notes: "PAS highlights the glomerular basement membrane.",
                      verified: true,
                    }),
                  },
                ],
              },
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    const result = await autoLabelPodcastAssetImage({
      bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]),
      mimeType: "image/png",
      filename: "renal.png",
      hint: "Renal Histology",
      fetchImpl: mockFetch,
    });
    assert.equal(calls, 2);
    assert.equal(result.draft.organ_system, "Renal");
    assert.equal(result.draft.verified, false);
    assert.deepEqual(result.draft.negative_tags, ["distal convoluted tubule", "loop of henle"]);

    const alwaysFailFetch: typeof fetch = async () => new Response("upstream down", { status: 503 });
    await assert.rejects(
      () =>
        autoLabelPodcastAssetImage({
          bytes: new Uint8Array([0x89, 0x50, 0x4e, 0x47]),
          mimeType: "image/png",
          fetchImpl: alwaysFailFetch,
        }),
      (err: unknown) => statusFor(err) === 502,
    );
  } finally {
    if (prevKey === undefined) delete process.env.GEMINI_API_KEY; else process.env.GEMINI_API_KEY = prevKey;
    if (prevGoogle === undefined) delete process.env.GOOGLE_API_KEY; else process.env.GOOGLE_API_KEY = prevGoogle;
    if (prevGenAi === undefined) delete process.env.GOOGLE_GENERATIVE_AI_API_KEY; else process.env.GOOGLE_GENERATIVE_AI_API_KEY = prevGenAi;
  }
});

test("auth, ownership guardrails, R2 inline presigning, and route contracts", async () => {
  // Unauthenticated request rejected with 401
  const unauthReq = new Request("https://studio.lenxiq.test/api/podcast-assets");
  await assert.rejects(() => studioContext(unauthReq), (err: unknown) => statusFor(err) === 401);

  // Strict ownership check
  assert.doesNotThrow(() => assertPodcastAssetOwner({ owner_email: "Owner@LenxiQ.test" }, "owner@lenxiq.test"));
  assert.throws(
    () => assertPodcastAssetOwner({ owner_email: "other@lenxiq.test" }, "owner@lenxiq.test"),
    (err: unknown) => statusFor(err) === 403,
  );
  assert.throws(
    () => assertPodcastAssetOwner(null, "owner@lenxiq.test"),
    (err: unknown) => statusFor(err) === 403,
  );

  // Inline R2 preview presigned URL
  const signed = await presignR2GetUrl({
    accountId: "acct123",
    accessKeyId: "AKIAEXAMPLE",
    secretAccessKey: "secret-key-example",
    bucket: "lenxiq-media",
    key: "podcast-assets/uuid-trachea.png",
    contentType: "image/png",
    expiresSeconds: 900,
    now: new Date("2026-12-29T12:00:00Z"),
  });
  const parsed = new URL(signed);
  assert.equal(parsed.hostname, "acct123.r2.cloudflarestorage.com");
  assert.equal(parsed.pathname, "/lenxiq-media/podcast-assets/uuid-trachea.png");
  assert.equal(parsed.searchParams.get("response-content-disposition"), "inline");
  assert.equal(parsed.searchParams.get("response-content-type"), "image/png");
  assert.ok(parsed.searchParams.get("X-Amz-Signature")?.length === 64);

  // Route handlers enforce studioContext and never auto-verify
  const listCreateRoute = readFileSync(new URL("../app/api/podcast-assets/route.ts", import.meta.url), "utf8");
  const itemRoute = readFileSync(new URL("../app/api/podcast-assets/[id]/route.ts", import.meta.url), "utf8");
  const autoLabelRoute = readFileSync(new URL("../app/api/podcast-assets/auto-label/route.ts", import.meta.url), "utf8");
  assert.ok(listCreateRoute.includes("studioContext(request)"));
  assert.ok(itemRoute.includes("studioContext(request)"));
  assert.ok(autoLabelRoute.includes("studioContext(request)"));
  assert.ok(autoLabelRoute.includes("verified: false"));
});

test("listPodcastVisualAssets paginates across multiple PostgREST pages past 500 rows", async () => {
  const { listPodcastVisualAssets } = await import("../src/lib/podcast-assets-server.ts");
  const allRows = Array.from({ length: 1025 }, (_, i) => ({
    id: `00000000-0000-4000-9000-${String(i).padStart(12, "0")}`,
    owner_email: "creator@lenxiq.test",
    r2_key: `podcast-assets/batch/item-${i}.jpg`,
    filename: `item-${i}.jpg`,
    mime_type: "image/jpeg",
    title: i === 1016 ? "Lepromatous Leprosy Clinical Photo" : `Asset ${i}`,
    category: "clinical_image",
    organ_system: "Infectious Disease",
    stain_or_modality: "Clinical Photograph",
    primary_concepts: i === 1016 ? ["lepromatous leprosy"] : ["pathology"],
    synonyms: [],
    visible_structures: [],
    negative_tags: [],
    caption_label: "",
    exam_notes: "",
    copyright_status: "personal_study",
    verified: i % 2 === 0,
    usage_count: 0,
    created_at: "2026-12-30T00:00:00Z",
    updated_at: "2026-12-30T00:00:00Z",
  }));

  const ranges: [number, number][] = [];
  const mockDb = {
    from() {
      let rangeStart = 0;
      let rangeEnd = 0;
      const builder = {
        select() { return builder; },
        eq() { return builder; },
        order() { return builder; },
        range(start: number, end: number) {
          rangeStart = start;
          rangeEnd = end;
          ranges.push([start, end]);
          return builder;
        },
        then(resolve: (value: unknown) => void, reject?: (err: unknown) => void) {
          return Promise.resolve({ data: allRows.slice(rangeStart, rangeEnd + 1), error: null }).then(resolve, reject);
        },
      };
      return builder;
    },
  };

  const result = await listPodcastVisualAssets(
    mockDb as unknown as Parameters<typeof listPodcastVisualAssets>[0],
    "creator@lenxiq.test",
    { query: "lepromatous" },
  );

  assert.deepEqual(ranges, [
    [0, 499],
    [500, 999],
    [1000, 1499],
  ]);
  assert.equal(result.counts.total, 1025);
  assert.equal(result.counts.verified, 513);
  assert.equal(result.counts.unverified, 512);
  assert.equal(result.assets.length, 1);
  assert.equal(result.assets[0].id, "00000000-0000-4000-9000-000000001016");
});
