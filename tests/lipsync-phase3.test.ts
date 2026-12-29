import test from "node:test";
import assert from "node:assert/strict";
import { normalizeDraft } from "../src/lib/studio.ts";
import { scriptPayload } from "../src/lib/studio-server.ts";
import {
  MODAL_APP_HARD_CAP_USD,
  MODAL_L4_GPU_RATE_USD_PER_SEC,
  MODAL_T4_GPU_RATE_USD_PER_SEC,
  MUSETALK_COLD_START_SECONDS,
  MUSETALK_GPU_SEC_PER_SPEAKING_SEC,
  estimateMuseTalkLipSync,
  estimatePodcastSpeakingSeconds,
} from "../src/lib/studio-ai-budget.ts";
import { buildTalkingCloseupPrompt, ensureFullCinemaBeats, hasTalkCue } from "../src/lib/studio-ai-director.ts";

test("Phase 3 lip-sync schema defaults and round-trips through normalizeDraft and scriptPayload", () => {
  // Podcast Studio defaults lipsync_enabled to true, while honoring explicit false.
  const podcastDefault = normalizeDraft({
    title: "Trachea Histology Podcast",
    description: "Dual-host breakdown of respiratory epithelium.",
    podcast_mode: true,
    custom_creation: true,
    scenes: [{ scene_number: 1, narration: "HOST_A: Let's review cilia.\nHOST_B: Sure thing.", search_queries: [] }],
  });
  assert.equal(podcastDefault.lipsync_enabled, true);
  assert.equal(podcastDefault.ai_lipsync_enabled, false);
  assert.equal(scriptPayload(podcastDefault).metadata.lipsync_enabled, true);

  const podcastOff = normalizeDraft({
    title: "Podcast Without Lip-Sync",
    description: "Static host plates only.",
    podcast_mode: true,
    lipsync_enabled: false,
    scenes: [{ scene_number: 1, narration: "HOST_A: Hello", search_queries: [] }],
  });
  assert.equal(podcastOff.lipsync_enabled, false);
  assert.equal(scriptPayload(podcastOff).metadata.lipsync_enabled, false);

  // AI Cinema defaults ai_lipsync_enabled to false (opt-in to protect credits) and preserves talking_closeup beats.
  const cinemaDefault = normalizeDraft({
    title: "Derinkuyu Documentary",
    ai_cinema_mode: true,
    ai_strategy: "full_cinema",
    scenes: [{
      scene_number: 1,
      narration: "Deep beneath Cappadocia...",
      search_queries: ["underground city"],
      ai_beats: [{ beat_index: 1, source: "ai_t2v", prompt: "Wide shot", duration_sec: 5 }],
    }],
  });
  assert.equal(cinemaDefault.ai_lipsync_enabled, false);
  assert.equal(scriptPayload(cinemaDefault).metadata.ai_lipsync_enabled, false);

  const cinemaOptIn = normalizeDraft({
    title: "Derinkuyu Documentary",
    ai_cinema_mode: true,
    ai_strategy: "full_cinema",
    ai_lipsync_enabled: true,
    scenes: [{
      scene_number: 1,
      narration: "[TALK] Look at how these ventilation shafts worked.",
      search_queries: ["ventilation shaft"],
      ai_beats: [{ beat_index: 1, source: "ai_t2v", prompt: "Medium close-up", duration_sec: 5, talking_closeup: true }],
    }],
  });
  assert.equal(cinemaOptIn.ai_lipsync_enabled, true);
  assert.equal(cinemaOptIn.scenes[0].ai_beats?.[0].talking_closeup, true);
  assert.equal(scriptPayload(cinemaOptIn).metadata.ai_lipsync_enabled, true);
});

test("MuseTalk v1.5 cost estimator computes accurate L4/T4 per-speaking-minute and selective visible-host spend", () => {
  const oneMinL4 = estimateMuseTalkLipSync({
    speakingSeconds: 60,
    visibleHostRatio: 1.0,
    gpuType: "L4",
    includeColdStart: false,
  });
  const expectedPerMinL4 = Math.round(60 * MUSETALK_GPU_SEC_PER_SPEAKING_SEC * MODAL_L4_GPU_RATE_USD_PER_SEC * 10_000) / 10_000;
  assert.equal(oneMinL4.per_speaking_minute_usd, expectedPerMinL4);
  assert.equal(oneMinL4.estimated_usd, expectedPerMinL4);
  assert.ok(oneMinL4.per_speaking_minute_usd > 0.005 && oneMinL4.per_speaking_minute_usd < 0.02);

  // Selective cutaway coverage reduces visible speaking seconds & GPU spend proportionally.
  const podcast5Min = estimateMuseTalkLipSync({
    speakingSeconds: 300,
    visibleHostRatio: 0.7,
    gpuType: "L4",
    includeColdStart: true,
  });
  assert.equal(podcast5Min.visible_speaking_seconds, 210);
  assert.equal(podcast5Min.gpu_seconds, 210 * MUSETALK_GPU_SEC_PER_SPEAKING_SEC + MUSETALK_COLD_START_SECONDS);
  assert.ok(podcast5Min.reserved_usd > podcast5Min.estimated_usd);
  assert.ok(podcast5Min.reserved_usd < MODAL_APP_HARD_CAP_USD);

  // T4 fallback is cheaper than L4.
  const oneMinT4 = estimateMuseTalkLipSync({
    speakingSeconds: 60,
    visibleHostRatio: 1.0,
    gpuType: "T4",
    includeColdStart: false,
  });
  assert.equal(oneMinT4.gpu_type, "T4");
  assert.ok(oneMinT4.estimated_usd < oneMinL4.estimated_usd);
  assert.equal(oneMinT4.per_speaking_minute_usd, Math.round(60 * MUSETALK_GPU_SEC_PER_SPEAKING_SEC * MODAL_T4_GPU_RATE_USD_PER_SEC * 10_000) / 10_000);

  // AI Cinema talking close-up beat estimate (e.g. 2 talking beats = 10s).
  const cinemaTalk = estimateMuseTalkLipSync({ talkingBeatCount: 2, visibleHostRatio: 1, gpuType: "L4" });
  assert.equal(cinemaTalk.speaking_seconds, 10);
  assert.ok(cinemaTalk.estimated_usd > 0 && cinemaTalk.estimated_usd < 0.02);

  // Script word count speaking duration estimator strips speaker tags & cues.
  const longDialogue = Array.from({ length: 150 }, (_, i) => `word${i}`).join(" ");
  const estSecs = estimatePodcastSpeakingSeconds(`HOST_A: [ASSET: Trachea] ${longDialogue}`);
  assert.equal(estSecs, 60);
});

test("AI Cinema [TALK] cues only trigger talking_closeup beats when ai_lipsync_enabled is true", () => {
  const baseDraft = normalizeDraft({
    title: "Heart Valves",
    ai_cinema_mode: true,
    ai_strategy: "full_cinema",
    ai_lipsync_enabled: false,
    scenes: [
      { scene_number: 1, narration: "[TALK] Watch how the mitral valve snaps shut.", search_queries: ["mitral valve"], estimated_duration: 5 },
      { scene_number: 2, narration: "Blood surges into the aorta.", search_queries: ["aorta"], estimated_duration: 5 },
    ],
  });
  assert.equal(hasTalkCue(baseDraft.scenes[0]), true);
  assert.equal(hasTalkCue(baseDraft.scenes[1]), false);

  const withoutOptIn = ensureFullCinemaBeats(baseDraft);
  assert.equal(withoutOptIn.scenes[0].ai_beats?.[0].talking_closeup, undefined);

  const withOptIn = ensureFullCinemaBeats({ ...baseDraft, ai_lipsync_enabled: true });
  assert.equal(withOptIn.scenes[0].ai_beats?.[0].talking_closeup, true);
  assert.equal(withOptIn.scenes[1].ai_beats?.[0].talking_closeup, undefined);
  assert.match(withOptIn.scenes[0].ai_beats?.[0].prompt || "", /front-facing speaker/i);

  const prompt = buildTalkingCloseupPrompt(baseDraft.scenes[0], "Clean clinical documentary.");
  assert.ok(!prompt.includes("[TALK]"));
  assert.match(prompt, /65mm lens/i);
});
