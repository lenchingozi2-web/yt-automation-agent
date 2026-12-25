import { test } from "node:test";
import assert from "node:assert/strict";
import {
  MODAL_APP_HARD_CAP_USD,
  MODAL_SOFT_WARNING_USD,
  RESERVATION_SAFETY_MULTIPLIER,
  UNVERIFIED_DEFAULT_GPU_RATES_USD_PER_SEC,
  UNVERIFIED_DEFAULT_SEC_PER_CLIP,
  decideModalBudget,
  estimateModalVideo,
  monthlySpendFromRows,
  utcModalMonthKey,
} from "../src/lib/studio-ai-budget.ts";

test("one-minute estimates preserve the planned five-second beat math", () => {
  const hook = estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "hook_only" });
  assert.equal(hook.total_beats, 12);
  assert.equal(hook.ai_beats, 2);
  assert.equal(hook.width, 832);
  assert.equal(hook.height, 480);
  assert.equal(hook.frames_per_beat, 121);

  const full = estimateModalVideo({ durationMinutes: 1, quality: "hd_720p", mode: "full_cinema" });
  assert.equal(full.total_beats, 12);
  assert.equal(full.ai_beats, 12);
  assert.equal(full.gpu_seconds, 12 * UNVERIFIED_DEFAULT_SEC_PER_CLIP.hd_720p.L40S);
  assert.equal(full.width, 1280);
  assert.equal(full.height, 704);
  assert.equal(full.estimated_usd, 1.5926);
  assert.equal(full.reserved_usd, 1.9908);
});

test("ten-minute mode and quality choices estimate expected beat totals and reservations", () => {
  const hook = estimateModalVideo({ durationMinutes: 10, quality: "eco_480p", mode: "hook_only" });
  const hybrid = estimateModalVideo({ durationMinutes: 10, quality: "eco_480p", mode: "hybrid" });
  const full = estimateModalVideo({ durationMinutes: 10, quality: "hd_720p", mode: "full_cinema" });

  assert.equal(hook.total_beats, 120);
  assert.equal(hook.ai_beats, 2);
  assert.equal(hybrid.ai_beats, 60);
  assert.equal(full.ai_beats, 120);
  assert.equal(full.gpu_seconds, 120 * UNVERIFIED_DEFAULT_SEC_PER_CLIP.hd_720p.L40S);
  assert.equal(full.estimated_usd, 15.9264);
  assert.equal(full.reserved_usd, 19.908);
  assert.equal(RESERVATION_SAFETY_MULTIPLIER, 1.25);
});

test("duration and GPU selection are validated", () => {
  assert.throws(() => estimateModalVideo({ durationMinutes: 0, quality: "eco_480p", mode: "hook_only" }), /positive integer/);
  assert.throws(() => estimateModalVideo({ durationMinutes: 11, quality: "eco_480p", mode: "hook_only" }), /between 1 and 10/);
  assert.equal(
    estimateModalVideo({ durationMinutes: 1, quality: "eco_480p", mode: "full_cinema", gpuType: "H100" }).gpu_type,
    "H100",
  );
  assert.ok(UNVERIFIED_DEFAULT_GPU_RATES_USD_PER_SEC.H100 > UNVERIFIED_DEFAULT_GPU_RATES_USD_PER_SEC.L40S);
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
  const result = decideModalBudget(7, tenMinuteFullHd.reserved_usd, false);
  assert.equal(result.allowed, false);
  assert.equal(result.projected_usage_usd, 26.908);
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

test("UTC month key follows the UTC billing boundary", () => {
  assert.equal(utcModalMonthKey(new Date("2027-01-01T00:00:00.000Z")), "2027-01");
  assert.equal(utcModalMonthKey(new Date("2026-12-31T23:59:59.999Z")), "2026-12");
});
