import { test } from "node:test";
import assert from "node:assert/strict";
import {
  MODAL_APP_HARD_CAP_USD,
  MODAL_BEAT_SECONDS,
  MODAL_CONTAINER_COLD_START_SECONDS,
  MODAL_FRAME_DERIVED_CLIP_SECONDS,
  MODAL_FRAMES_PER_BEAT,
  MODAL_L40S_GPU_RATE_USD_PER_SEC,
  MODAL_L40S_SECONDS_PER_CLIP,
  MODAL_MAX_CLIPS_PER_CHUNK,
  MODAL_QUALITY_DIMENSIONS,
  MODAL_SOFT_WARNING_USD,
  RESERVATION_SAFETY_MULTIPLIER,
  adaptiveModalContainerCount,
  chunkBeatsForModal,
  decideModalBudget,
  estimateModalVideo,
  getMonthlyModalUsage,
  monthlyPendingFromRows,
  monthlyPendingRowsFromRows,
  monthlySpendFromRows,
  utcModalMonthKey,
} from "../src/lib/studio-ai-budget.ts";

const beat = (beat_index: number, source?: string) => ({
  beat_index,
  ...(source ? { source } : {}),
  duration_sec: 5,
});

test("uses the verified L40S constants and exact tier dimensions and chunk ceilings", () => {
  assert.equal(MODAL_L40S_GPU_RATE_USD_PER_SEC, 0.000553);
  assert.equal(RESERVATION_SAFETY_MULTIPLIER, 1.25);
  assert.equal(MODAL_CONTAINER_COLD_START_SECONDS, 27);
  assert.equal(MODAL_BEAT_SECONDS, 5);
  assert.equal(MODAL_FRAMES_PER_BEAT, 121);
  assert.ok(Math.abs(MODAL_FRAME_DERIVED_CLIP_SECONDS - 5.04) < 0.01);
  assert.deepEqual(MODAL_L40S_SECONDS_PER_CLIP, { eco_480p: 51.2, balanced: 62.5, hd_720p: 62.5 });
  assert.deepEqual(MODAL_MAX_CLIPS_PER_CHUNK, { eco_480p: 5, balanced: 5, hd_720p: 5 });
  assert.deepEqual(MODAL_QUALITY_DIMENSIONS.eco_480p, {
    width: 1280,
    height: 704,
    portrait: { width: 704, height: 1280 },
  });
  assert.deepEqual(MODAL_QUALITY_DIMENSIONS.balanced, {
    width: 1280,
    height: 704,
    portrait: { width: 704, height: 1280 },
  });
  assert.deepEqual(MODAL_QUALITY_DIMENSIONS.hd_720p, {
    width: 1280,
    height: 704,
    portrait: { width: 704, height: 1280 },
  });
});

test("one-minute estimates include L40S clip time and one-container cold start", () => {
  const hook = estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "hook_only" });
  assert.equal(hook.total_beats, 12);
  assert.equal(hook.ai_beats, 2);
  assert.equal(hook.containers, 1);
  assert.equal(hook.gpu_seconds, 2 * 51.2 + 27);
  assert.equal(hook.estimated_usd, 0.0716);
  assert.equal(hook.reserved_usd, 0.0895);
  assert.equal(hook.width, 1280);
  assert.equal(hook.height, 704);
  assert.equal(hook.frames_per_beat, 121);

  const portraitEco = estimateModalVideo({ durationMinutes: 1, durationSeconds: 30, quality: "eco_480p", mode: "full_cinema", format: "9:16" });
  assert.equal(portraitEco.total_beats, 6);
  assert.equal(portraitEco.ai_beats, 6);
  assert.equal(portraitEco.width, 704);
  assert.equal(portraitEco.height, 1280);

  const full = estimateModalVideo({ durationMinutes: 1, quality: "hd_720p", mode: "full_cinema" });
  assert.equal(full.total_beats, 12);
  assert.equal(full.ai_beats, 12);
  assert.equal(full.containers, 2);
  assert.equal(full.gpu_seconds, 12 * 62.5 + 2 * 27);
  assert.equal(full.estimated_usd, 0.4446);
  assert.equal(full.reserved_usd, 0.5558);
  assert.equal(full.width, 1280);
  assert.equal(full.height, 704);
});

test("targeted clip estimates and portrait HD geometry use measured per-clip constants", () => {
  const revision = estimateModalVideo({ durationMinutes: 1, quality: "hd_720p", mode: "full_cinema", aiBeatCount: 3, format: "9:16" });
  assert.equal(revision.ai_beats, 3);
  assert.equal(revision.containers, 1);
  assert.equal(revision.gpu_seconds, 3 * 62.5 + 27);
  assert.equal(revision.width, 704);
  assert.equal(revision.height, 1280);
  assert.throws(() => estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "hybrid", aiBeatCount: 13 }), /between zero and the video's beat count/);
});

test("ten-minute mode allocations and reservations use adaptive containers", () => {
  const hook = estimateModalVideo({ durationMinutes: 10, quality: "eco_480p", mode: "hook_only" });
  const hybrid = estimateModalVideo({ durationMinutes: 10, quality: "eco_480p", mode: "hybrid" });
  const full = estimateModalVideo({ durationMinutes: 10, quality: "hd_720p", mode: "full_cinema" });

  assert.equal(hook.total_beats, 120);
  assert.equal(hook.ai_beats, 2);
  assert.equal(hybrid.ai_beats, 60);
  assert.equal(hybrid.containers, 3);
  assert.equal(hybrid.gpu_seconds, 60 * 51.2 + 3 * 27);
  assert.equal(hybrid.estimated_usd, 1.7436);
  assert.equal(hybrid.reserved_usd, 2.1795);
  assert.equal(full.ai_beats, 120);
  assert.equal(full.containers, 4);
  assert.equal(full.gpu_seconds, 120 * 62.5 + 4 * 27);
  assert.equal(full.estimated_usd, 4.2072);
  assert.equal(full.reserved_usd, 5.259);
});

test("adaptive container count respects every boundary and never exceeds four", () => {
  for (const [clips, containers] of [[0, 0], [1, 1], [10, 1], [11, 2], [25, 2], [26, 3], [60, 3], [61, 4], [10_000, 4]]) {
    assert.equal(adaptiveModalContainerCount(clips), containers);
  }
  assert.throws(() => adaptiveModalContainerCount(-1), /non-negative integer/);
  assert.throws(() => adaptiveModalContainerCount(1.5), /non-negative integer/);
});

test("chunking respects eco, balanced, and HD per-chunk clip ceilings", () => {
  const beats = Array.from({ length: 12 }, (_, index) => beat(index + 1));
  const eco = chunkBeatsForModal(beats, "eco_480p");
  const balanced = chunkBeatsForModal(beats, "balanced");
  const hd = chunkBeatsForModal(beats, "hd_720p");
  assert.deepEqual(eco.map((chunk) => chunk.length), [5, 5, 2]);
  assert.deepEqual(balanced.map((chunk) => chunk.length), [5, 5, 2]);
  assert.deepEqual(hd.map((chunk) => chunk.length), [5, 5, 2]);
  assert.ok(eco.every((chunk) => chunk.length <= 5));
  assert.ok(balanced.every((chunk) => chunk.length <= 5));
  assert.ok(hd.every((chunk) => chunk.length <= 5));
  assert.deepEqual(chunkBeatsForModal([], "eco_480p"), []);
});

test("chunking keeps each consecutive ai_i2v_chain group together", () => {
  const beats = [
    beat(1), beat(2), beat(3), beat(4, "ai_t2v"),
    beat(5, "ai_i2v_chain"), beat(6, "ai_i2v_chain"),
    beat(7), beat(8),
  ];
  const chunks = chunkBeatsForModal(beats, "hd_720p");
  assert.deepEqual(chunks.map((chunk) => chunk.map((item) => item.beat_index)), [[1, 2, 3], [4, 5, 6, 7, 8]]);
  const chainLocations = chunks.map((chunk, index) => chunk.some((item) => item.source === "ai_i2v_chain") ? index : -1)
    .filter((index) => index !== -1);
  assert.deepEqual(chainLocations, [1]);
  assert.ok(chunks[1].some((item) => item.beat_index === 4 && item.source === "ai_t2v"));
  assert.ok(chunks.every((chunk) => chunk.length <= 5));
});

test("chunking rejects a chain group that cannot fit within its tier ceiling", () => {
  const sixBeatChain = Array.from({ length: 6 }, (_, index) => beat(index + 1, "ai_i2v_chain"));
  assert.throws(() => chunkBeatsForModal(sixBeatChain, "hd_720p"), /ai_i2v_chain group of 6 beats exceeds/);
});

test("duration and GPU selection are validated", () => {
  assert.throws(() => estimateModalVideo({ durationMinutes: 0, quality: "eco_480p", mode: "hook_only" }), /positive integer/);
  assert.throws(() => estimateModalVideo({ durationMinutes: 11, quality: "eco_480p", mode: "hook_only" }), /between 1 and 10/);
  assert.equal(estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "full_cinema" }).gpu_type, "L40S");
  assert.throws(() => estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "full_cinema", gpuType: "H100" as unknown as "L40S" }), /gpuType must be L40S/);
});

test("the monthly gate warns at $22 without blocking under the hard cap", () => {
  const result = decideModalBudget(MODAL_SOFT_WARNING_USD - 0.01, 0.02, false);
  assert.equal(result.allowed, true);
  assert.equal(result.warning, true);
  assert.equal(result.action, "warn");
  assert.equal(result.projected_usage_usd, 22.01);
});

test("the monthly gate blocks over $26.50 and downgrades when fallback is enabled", () => {
  const blocked = decideModalBudget(MODAL_APP_HARD_CAP_USD - 0.01, 0.02, false);
  assert.equal(blocked.allowed, false);
  assert.equal(blocked.action, "block");

  const fallback = decideModalBudget(MODAL_APP_HARD_CAP_USD - 0.01, 0.02, true);
  assert.equal(fallback.allowed, false);
  assert.equal(fallback.action, "fallback");
  assert.match(fallback.reason || "", /non-AI visuals/);
});

test("the reservation safety multiplier is included before the hard-cap decision", () => {
  const tenMinuteFullHd = estimateModalVideo({ durationMinutes: 10, quality: "hd_720p", mode: "full_cinema" });
  const result = decideModalBudget(24, tenMinuteFullHd.reserved_usd, false);
  assert.equal(result.allowed, false);
  assert.equal(result.projected_usage_usd, 29.259);
});

test("duplicate request IDs are counted once, preferring the greatest recorded amount", () => {
  const rows = [
    { month_key: "2026-12", request_id: "request-1", estimated_usd: 2, actual_usd: null },
    { month_key: "2026-12", request_id: "request-1", estimated_usd: 2, actual_usd: 1.5 },
    { month_key: "2026-12", request_id: "request-2", estimated_usd: 0.75, actual_usd: null },
    { month_key: "2026-12", request_id: null, estimated_usd: 0.25, actual_usd: null },
  ];
  assert.equal(monthlySpendFromRows(rows), 3);
});

test("pending reservations report their reserved amounts and row count separately", () => {
  const rows = [
    { month_key: "2026-12", request_id: "pending-1", estimated_usd: 1.25, actual_usd: null, status: "reserved" },
    { month_key: "2026-12", request_id: "pending-1", estimated_usd: 1.25, actual_usd: null, status: "reserved" },
    { month_key: "2026-12", request_id: "done-1", estimated_usd: 2, actual_usd: 1.5, status: "completed" },
  ];
  assert.equal(monthlyPendingFromRows(rows), 1.25);
  assert.equal(monthlyPendingRowsFromRows(rows), 2);
});

test("UTC month key follows the UTC billing boundary", () => {
  assert.equal(utcModalMonthKey(new Date("2027-01-01T00:00:00.000Z")), "2027-01");
  assert.equal(utcModalMonthKey(new Date("2026-12-31T23:59:59.999Z")), "2026-12");
});


test("empty monthly ledger reports zero spend instead of an unavailable budget", async () => {
  const client = {
    from() {
      return {
        select() { return this; },
        eq() { return this; },
        order() { return this; },
        async range() { return { data: [], error: null }; },
      };
    },
  } as never;
  const usage = await getMonthlyModalUsage(client, new Date("2026-12-25T12:00:00.000Z"));
  assert.equal(usage.total_usd, 0);
  assert.equal(usage.pending_usd, 0);
  assert.equal(usage.rows, 0);
  const remaining = Math.min(MODAL_APP_HARD_CAP_USD, 28) - usage.total_usd;
  assert.equal(remaining, 26.5);
});
