import { test } from "node:test";
import assert from "node:assert/strict";
import { directAiCinema } from "../src/lib/studio-ai-director.ts";
import { normalizeDraft, type Draft } from "../src/lib/studio.ts";
import {
  MODAL_FRAMES_PER_BEAT,
  MODAL_QUALITY_DIMENSIONS,
  MODAL_VIDEO_FPS,
} from "../src/lib/studio-ai-budget.ts";
import { readUpstreamErrorDetail, runtimeEnv, sanitizeUpstreamError } from "../src/lib/studio-env.ts";
import { dispatchWorkflow } from "../src/lib/studio-dispatch.ts";
import { errorResponse } from "../src/lib/studio-server.ts";

test("AI Cinema draft payload built by the Cloudflare Worker satisfies modal_worker constraints", async () => {
  const input: Draft = {
    title: "How neural circuits adapt during sleep",
    description: "Short documentary.",
    tags: ["science"],
    format: "16:9",
    duration_seconds: 60,
    ai_cinema_mode: true,
    ai_video_tier: "eco_480p",
    ai_strategy: "hybrid",
    ai_style_bible: "Documentary realism: muted teal shadows, warm practical lamps, steady 35mm camera.",
    ai_fallback_on_cap: true,
    ai_include_presenter: false,
    scenes: [
      { scene_number: 1, narration: "During deep sleep, neural circuits replay daytime activity.", search_queries: ["sleep laboratory"], estimated_duration: 30 },
      { scene_number: 2, narration: "Synaptic connections reorganize to preserve essential memories.", search_queries: ["brain microscope"], estimated_duration: 30 },
    ],
  };

  const directed = await directAiCinema(input, { tier: "eco_480p", strategy: "hybrid", includePresenter: false });
  const roundTripped = normalizeDraft(directed);
  assert.equal(roundTripped.ai_cinema_mode, true);
  assert.equal(roundTripped.ai_video_tier, "eco_480p");
  assert.equal(roundTripped.ai_strategy, "hybrid");
  assert.ok(roundTripped.ai_style_bible && roundTripped.ai_style_bible.includes("Documentary realism"));

  const allBeats = roundTripped.scenes.flatMap(scene => scene.ai_beats || []);
  const aiBeats = allBeats.filter(beat => beat.source === "ai_t2v" || beat.source === "ai_i2v_chain");
  assert.equal(aiBeats.length, 6);
  for (const beat of aiBeats) {
    assert.ok(Number.isInteger(beat.beat_index) && beat.beat_index >= 1);
    assert.ok(beat.prompt.trim().length >= 1 && beat.prompt.length <= 4000);
  }

  for (const tier of ["eco_480p", "hd_720p"] as const) {
    const dim = MODAL_QUALITY_DIMENSIONS[tier];
    assert.equal(dim.width % 32, 0);
    assert.equal(dim.height % 32, 0);
    assert.ok(dim.width * dim.height <= 1280 * 704);
    if (dim.portrait) {
      assert.equal(dim.portrait.width % 32, 0);
      assert.equal(dim.portrait.height % 32, 0);
      assert.ok(dim.portrait.width * dim.portrait.height <= 1280 * 704);
    }
  }
  assert.equal(MODAL_VIDEO_FPS, 24);
  assert.equal((MODAL_FRAMES_PER_BEAT - 1) % 4, 0);
});

test("Cloudflare Worker surfaces bounded safe upstream error bodies instead of bare HTTP 500", async () => {
  const jsonResponse = new Response(
    JSON.stringify({ ok: false, stage: "spawn_render", error: "Modal GPU quota reached for https://r2.example/x.mp4?X-Amz-Signature=SECRET Bearer tok_123" }),
    { status: 500, headers: { "Content-Type": "application/json" } },
  );
  const detail = await readUpstreamErrorDetail(jsonResponse);
  assert.match(detail, /^\[spawn_render\] Modal GPU quota reached/);
  assert.ok(!detail.includes("SECRET"));
  assert.ok(!detail.includes("tok_123"));
  assert.ok(detail.includes("?<redacted>"));
  assert.ok(detail.includes("Bearer <redacted>"));

  const htmlResponse = new Response("<html><body><h1>502 Bad Gateway</h1><p>Upstream timeout</p></body></html>", { status: 502 });
  const htmlDetail = await readUpstreamErrorDetail(htmlResponse);
  assert.equal(htmlDetail, "502 Bad Gateway Upstream timeout");

  await assert.rejects(
    dispatchWorkflow("token", "studio_worker.yml", undefined, async () =>
      new Response(JSON.stringify({ message: "Workflow disabled" }), { status: 500 })),
    /Studio worker dispatch failed: HTTP 500: Workflow disabled/,
  );

  const structured = errorResponse(new Error("Upstream failed with Bearer secret_token_abc"), "ai_budget");
  assert.equal(structured.ok, false);
  assert.equal(structured.stage, "ai_budget");
  assert.ok(!structured.error.includes("secret_token_abc"));
  assert.ok(sanitizeUpstreamError("x".repeat(500), 100).length <= 100);
});

test("runtimeEnv reads Cloudflare Worker env bindings before process.env", () => {
  const g = globalThis as typeof globalThis & { __LENSIQ_CLOUDFLARE_ENV__?: Record<string, string> };
  const prev = g.__LENSIQ_CLOUDFLARE_ENV__;
  g.__LENSIQ_CLOUDFLARE_ENV__ = { TEST_CF_SECRET: "from-cf-env" };
  try {
    assert.equal(runtimeEnv("TEST_CF_SECRET"), "from-cf-env");
  } finally {
    g.__LENSIQ_CLOUDFLARE_ENV__ = prev;
  }
});
