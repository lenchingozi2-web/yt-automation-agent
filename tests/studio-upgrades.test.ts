import { test } from "node:test";
import assert from "node:assert/strict";
import { normalizeDraft, normalizeVideo } from "../src/lib/studio.ts";
import {
  ANTI_HAZE_NEGATIVE_PROMPT,
  buildCinematicCtaPrompt,
  buildFallbackAiPrompt,
  directAiCinema,
  ensureFullCinemaBeats,
  isCtaNarration,
} from "../src/lib/studio-ai-director.ts";
import {
  attachmentContentDisposition,
  downloadHeaders,
  presignR2AttachmentUrl,
  resolveR2RenderKeyDownload,
  safeDownloadFilename,
} from "../src/lib/studio-download.ts";
import { scriptPayload, statusFor, studioContext } from "../src/lib/studio-server.ts";
import { readFileSync } from "node:fs";

test("Full Cinema ensures every narrative scene and CTA outro get AI Cinema beats with Style Bible, shot variety, anti-haze clarity, and zero Pixabay beats", async () => {
  const styleBible = "Anamorphic 35mm documentary realism, warm amber tungsten lighting, shallow depth of field";
  const draft = normalizeDraft({
    title: "How Quantum Clocks Keep GPS Accurate",
    format: "16:9",
    duration_seconds: 60,
    ai_cinema_mode: true,
    ai_video_tier: "hd_720p",
    ai_strategy: "full_cinema",
    ai_style_bible: styleBible,
    ai_include_presenter: false,
    scenes: [
      { scene_number: 1, narration: "Engineers inspect an atomic clock chamber in crisp detail.", search_queries: ["satellite orbit"], estimated_duration: 15 },
      { scene_number: 2, narration: "A physicist checks the glowing cesium frequency gauge closely.", search_queries: ["city map navigation"], estimated_duration: 15 },
      { scene_number: 3, narration: "Like this video and subscribe to LenxiQ for more deep science stories.", search_queries: ["subscribe animation"], estimated_duration: 5 },
    ],
  });

  const directed = await directAiCinema(draft, {
    tier: "hd_720p",
    strategy: "full_cinema",
    includePresenter: false,
  });
  const finalized = ensureFullCinemaBeats(directed);

  assert.equal(isCtaNarration(finalized.scenes[2].narration), true);
  for (const scene of finalized.scenes) {
    assert.ok(scene.ai_beats && scene.ai_beats.length > 0, `Scene ${scene.scene_number} must have AI beats`);
    for (const beat of scene.ai_beats) {
      assert.notEqual(beat.source, "pixabay", "Full Cinema must never emit Pixabay beats");
      assert.ok(beat.source === "ai_t2v" || beat.source === "ai_i2v_chain");
      assert.ok(beat.prompt.toLowerCase().includes("anamorphic 35mm"), "Style Bible must be reinforced in every beat prompt");
    }
    // First beat of a new scene must never chain I2V from an unrelated prior scene
    assert.equal(scene.ai_beats[0].source, "ai_t2v");
  }

  // Story beats with includePresenter=false must NOT suppress faces with "no presenter" and must vary shot sizes
  const sampleBeats = [0, 1, 2, 3].map((offset) =>
    buildFallbackAiPrompt(finalized.scenes[0], styleBible, false, offset).toLowerCase(),
  );
  for (const prompt of sampleBeats) {
    assert.equal(prompt.includes("no presenter"), false, "Story beats must not emit face-suppressing 'no presenter'");
    assert.ok(prompt.includes("crystal-clear air"), "Story beats must enforce anti-haze clarity");
    assert.ok(prompt.includes("visible faces"), "Story beats must allow expressive human faces");
  }
  const combined = sampleBeats.join("\n");
  assert.ok(combined.includes("wide establishing shot"));
  assert.ok(combined.includes("medium shot"));
  assert.ok(combined.includes("medium close-up"));
  assert.ok(combined.includes("tight expressive close-up"));

  // Negative prompt guards against haze, blur, distant specks, faceless/deformed faces, and dark bands
  for (const term of ["hazy", "foggy", "blurry", "washed out", "distant tiny figures", "faceless", "deformed face", "black bar"]) {
    assert.ok(ANTI_HAZE_NEGATIVE_PROMPT.toLowerCase().includes(term), `Missing negative term: ${term}`);
  }

  const ctaPrompt = finalized.scenes[2].ai_beats![0].prompt.toLowerCase();
  assert.ok(ctaPrompt.includes("no studio host") || ctaPrompt.includes("cinematic"), "CTA outro must be cinematic AI imagery, not a legacy avatar");
  assert.ok(buildCinematicCtaPrompt(draft.title, styleBible, false).includes("Anamorphic 35mm"));
});

test("ensureFullCinemaBeats upgrades an un-directed CTA scene appended after AI direction", () => {
  const draft = normalizeDraft({
    title: "Solar Microgrids in Lagos",
    format: "16:9",
    duration_seconds: 60,
    ai_cinema_mode: true,
    ai_strategy: "full_cinema",
    ai_style_bible: "Warm golden-hour documentary look",
    scenes: [
      {
        scene_number: 1,
        narration: "Rooftop arrays are reshaping neighborhood power reliability.",
        search_queries: ["solar panels"],
        estimated_duration: 10,
        ai_beats: [
          { beat_index: 1, source: "ai_t2v", prompt: "Warm golden-hour documentary look, rooftop solar panels", duration_sec: 5 },
          { beat_index: 2, source: "ai_i2v_chain", prompt: "Warm golden-hour documentary look, electrical meter", duration_sec: 5 },
        ],
      },
      {
        scene_number: 2,
        narration: "If this breakdown helped, like this video and subscribe to LenxiQ for more.",
        search_queries: ["studio outro"],
        estimated_duration: 5,
      },
    ],
  });

  const upgraded = ensureFullCinemaBeats(draft);
  const ctaBeats = upgraded.scenes[1].ai_beats;
  assert.ok(ctaBeats && ctaBeats.length >= 1);
  assert.equal(ctaBeats[0].source, "ai_t2v");
  assert.equal(ctaBeats[0].beat_index, 3);
  assert.ok(ctaBeats[0].prompt.includes("Warm golden-hour documentary look"));
});

test("global thumbnail_mode defaults to brand and round-trips video_frame through payload and normalization", () => {
  const legacy = normalizeDraft({
    title: "Legacy queued job",
    scenes: [{ narration: "Opening line." }],
  });
  assert.equal(legacy.thumbnail_mode, "brand");

  const videoFrame = normalizeDraft({
    title: "Auto frame thumbnail video",
    thumbnail_mode: "video_frame",
    scenes: [{ narration: "Sharp daylight shot over a modern bridge." }],
  });
  assert.equal(videoFrame.thumbnail_mode, "video_frame");

  const payload = scriptPayload(videoFrame);
  assert.equal(payload.metadata.thumbnail_mode, "video_frame");

  const restored = normalizeVideo({
    id: "11111111-1111-4111-8111-111111111111",
    status: "completed",
    title: videoFrame.title,
    script: JSON.stringify(payload),
  });
  assert.equal(restored.thumbnail_mode, "video_frame");
});

test("mobile download helpers produce safe filenames, attachment headers, and valid SigV4 R2 attachment URLs", async () => {
  assert.equal(safeDownloadFilename("Café & Quantum: 100% Real! / ../etc", "review"), "cafe-quantum-100-real-etc.mp4");
  assert.equal(safeDownloadFilename("AI Cinema Film", "master"), "ai-cinema-film-master.mp4");
  assert.equal(safeDownloadFilename("   !!!   ", "review"), "lenxiq-studio-video.mp4");

  const disposition = attachmentContentDisposition("ai-cinema-film.mp4");
  assert.ok(disposition.startsWith('attachment; filename="ai-cinema-film.mp4"'));
  assert.ok(disposition.includes("filename*=UTF-8''ai-cinema-film.mp4"));

  const headers = downloadHeaders("ai-cinema-film.mp4", { "Content-Length": "12345" });
  assert.equal(headers["Content-Type"], "video/mp4");
  assert.ok(headers["Content-Disposition"].startsWith("attachment;"));
  assert.equal(headers["Cache-Control"], "private, no-store, max-age=0");
  assert.equal(headers["X-Content-Type-Options"], "nosniff");
  assert.equal(headers["Content-Length"], "12345");

  const signed = await presignR2AttachmentUrl({
    accountId: "acc123",
    accessKeyId: "AKIAEXAMPLE",
    secretAccessKey: "secret-key-example",
    bucket: "lenxiq-studio",
    key: "renders/11111111-1111-4111-8111-111111111111.mp4",
    filename: "ai-cinema-film-master.mp4",
    expiresSeconds: 300,
    now: new Date("2026-12-29T10:00:00.000Z"),
  });
  const parsed = new URL(signed);
  assert.equal(parsed.hostname, "acc123.r2.cloudflarestorage.com");
  assert.equal(parsed.pathname, "/lenxiq-studio/renders/11111111-1111-4111-8111-111111111111.mp4");
  assert.equal(parsed.searchParams.get("X-Amz-Algorithm"), "AWS4-HMAC-SHA256");
  assert.equal(parsed.searchParams.get("X-Amz-Expires"), "300");
  assert.equal(parsed.searchParams.get("response-content-type"), "video/mp4");
  assert.ok((parsed.searchParams.get("response-content-disposition") || "").startsWith('attachment; filename="ai-cinema-film-master.mp4"'));
  assert.match(parsed.searchParams.get("X-Amz-Signature") || "", /^[0-9a-f]{64}$/);
});

test("R2 render download key validation rejects path traversal and non-render paths", async () => {
  await assert.rejects(
    () => resolveR2RenderKeyDownload("../secrets.mp4"),
    (error: unknown) => Boolean(error && typeof error === "object" && "status" in error && (error as { status: number }).status === 400),
  );
  await assert.rejects(
    () => resolveR2RenderKeyDownload("avatars/host.mp4"),
    (error: unknown) => Boolean(error && typeof error === "object" && "status" in error && (error as { status: number }).status === 400),
  );
});

test("download route requires strict studioContext auth and rejects unauthenticated requests with 401", async () => {
  const routeSource = readFileSync(new URL("../app/api/videos/download/route.ts", import.meta.url), "utf8");
  assert.ok(routeSource.includes("await studioContext(request)"), "Download route must enforce studioContext auth");
  assert.ok(routeSource.includes("downloadHeaders("), "Download route must send attachment headers");

  const req = new Request("https://studio.lenxiq.test/api/videos/download?id=11111111-1111-4111-8111-111111111111&mode=url");
  await assert.rejects(
    () => studioContext(req),
    (error: unknown) => statusFor(error) === 401,
  );
});
