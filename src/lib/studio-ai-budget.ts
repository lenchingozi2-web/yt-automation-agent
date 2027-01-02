import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { runtimeEnv, sanitizeUpstreamError } from "./studio-env.ts";

/** Modal Starter plan's currently advertised monthly compute credit. */
export const MODAL_FREE_CREDIT_USD = 30.0;
/** Keep an additional cushion below the free-credit amount. */
export const MODAL_PLATFORM_CAP_USD = 28.0;
/** Application-enforced monthly reservation ceiling. */
export const MODAL_APP_HARD_CAP_USD = 26.5;
export const MODAL_SOFT_WARNING_USD = 22.0;
export const RESERVATION_SAFETY_MULTIPLIER = 1.25;
export const MODAL_VIDEO_FPS = 24;
export const MODAL_BEAT_SECONDS = 5;
export const MODAL_FRAMES_PER_BEAT = 121;
export const MODAL_FRAME_DERIVED_CLIP_SECONDS = MODAL_FRAMES_PER_BEAT / MODAL_VIDEO_FPS;
export const MODAL_L40S_GPU_RATE_USD_PER_SEC = 0.000553;
export const MODAL_L4_GPU_RATE_USD_PER_SEC = 0.000222;
export const MODAL_T4_GPU_RATE_USD_PER_SEC = 0.000164;
export const MUSETALK_GPU_SEC_PER_SPEAKING_SEC = 0.75;
export const MUSETALK_COLD_START_SECONDS = 18;
export const MODAL_CONTAINER_COLD_START_SECONDS = 27;
export const MODAL_L40S_SECONDS_PER_CLIP: Record<ModalQuality, number> = {
  eco_480p: 51.2,
  balanced: 62.5,
  hd_720p: 62.5,
};
export const MODAL_MAX_CLIPS_PER_CHUNK: Record<ModalQuality, number> = {
  eco_480p: 5,
  balanced: 5,
  hd_720p: 5,
};
export const MODAL_QUALITY_DIMENSIONS: Record<ModalQuality, { width: number; height: number; portrait?: { width: number; height: number } }> = {
  // Wan2.2-TI2V-5B-Turbo is strictly 720p-native (1280x704 / 704x1280).
  // NEVER drop eco below native 720p (480x832 produces melted rainbow distortion).
  eco_480p: { width: 1280, height: 704, portrait: { width: 704, height: 1280 } },
  balanced: { width: 1280, height: 704, portrait: { width: 704, height: 1280 } },
  hd_720p: { width: 1280, height: 704, portrait: { width: 704, height: 1280 } },
};

export type ModalGpuType = "L40S";
export type MuseTalkGpuType = "L4" | "T4";
export type ModalQuality = "eco_480p" | "balanced" | "hd_720p";
export type ModalCinemaMode = "hook_only" | "hybrid" | "full_cinema";

export type MuseTalkEstimateInput = {
  speakingSeconds?: number;
  scriptWordCount?: number;
  /** Fraction of speaking time with host visible on camera (0.0–1.0). Default 0.85 for broadcast showcase/PiP. */
  visibleHostRatio?: number;
  talkingBeatCount?: number;
  gpuType?: MuseTalkGpuType;
  includeColdStart?: boolean;
};

export type MuseTalkEstimate = {
  speaking_seconds: number;
  visible_speaking_seconds: number;
  gpu_type: MuseTalkGpuType;
  gpu_seconds: number;
  estimated_usd: number;
  reserved_usd: number;
  per_speaking_minute_usd: number;
};

export type ModalBeatForChunk = {
  beat_index: number;
  source?: string;
  duration_sec?: number;
};

/** Map the number of generated clips to the supported L40S container count. */
export function adaptiveModalContainerCount(aiClipCount: number): number {
  if (!Number.isInteger(aiClipCount) || aiClipCount < 0) {
    throw new RangeError("aiClipCount must be a non-negative integer.");
  }
  if (aiClipCount === 0) return 0;
  if (aiClipCount <= 10) return 1;
  if (aiClipCount <= 25) return 2;
  if (aiClipCount <= 60) return 3;
  return 4;
}

/**
 * Split beats into render chunks without exceeding the quality's clip ceiling.
 * Each ai_t2v seed and its consecutive ai_i2v_chain continuations form an
 * indivisible group; an oversized group is rejected because it cannot be
 * safely chunked without breaking visual continuity.
 */
export function chunkBeatsForModal<T extends ModalBeatForChunk>(
  beats: readonly T[],
  quality: ModalQuality,
): T[][] {
  if (quality !== "eco_480p" && quality !== "balanced" && quality !== "hd_720p") {
    throw new TypeError("quality must be eco_480p, balanced, or hd_720p.");
  }
  const maxClips = MODAL_MAX_CLIPS_PER_CHUNK[quality];
  const groups: T[][] = [];
  for (let index = 0; index < beats.length;) {
    const beat = beats[index];
    if (!Number.isInteger(beat.beat_index)) {
      throw new TypeError("Each beat must have an integer beat_index.");
    }
    const group = [beat];
    index += 1;
    if (beat.source === "ai_t2v" || beat.source === "ai_i2v_chain") {
      while (index < beats.length && beats[index].source === "ai_i2v_chain") {
        if (!Number.isInteger(beats[index].beat_index)) {
          throw new TypeError("Each beat must have an integer beat_index.");
        }
        group.push(beats[index]);
        index += 1;
      }
    }
    if (group.length > maxClips) {
      throw new RangeError(`An ai_i2v_chain group of ${group.length} beats exceeds the ${quality} chunk limit of ${maxClips}.`);
    }
    groups.push(group);
  }

  const chunks: T[][] = [];
  let current: T[] = [];
  for (const group of groups) {
    if (current.length + group.length > maxClips) {
      chunks.push(current);
      current = [];
    }
    current.push(...group);
  }
  if (current.length) chunks.push(current);
  return chunks;
}

export type ModalEstimateInput = {
  durationMinutes: number;
  durationSeconds?: number;
  quality: ModalQuality;
  mode: ModalCinemaMode;
  gpuType?: ModalGpuType;
  aiBeatCount?: number;
  format?: "16:9" | "9:16";
};

export type ModalVideoEstimate = {
  duration_minutes: number;
  quality: ModalQuality;
  mode: ModalCinemaMode;
  gpu_type: ModalGpuType;
  width: number;
  height: number;
  fps: number;
  frames_per_beat: number;
  total_beats: number;
  ai_beats: number;
  containers: number;
  gpu_seconds: number;
  estimated_usd: number;
  reserved_usd: number;
};

export type ModalLedgerRow = {
  id?: string;
  month_key: string;
  request_id: string | null;
  estimated_usd: number | string | null;
  actual_usd: number | string | null;
  status?: string;
};

export type ModalBudgetDecision = {
  allowed: boolean;
  action: "allow" | "warn" | "fallback" | "block";
  monthly_usage_usd: number;
  reservation_usd: number;
  projected_usage_usd: number;
  remaining_usd: number;
  warning: boolean;
  reason?: string;
};

export type MonthlyModalUsage = {
  month_key: string;
  total_usd: number;
  pending_usd: number;
  pending_rows: number;
  rows: number;
};

export class ModalLedgerUnavailableError extends Error {
  readonly code = "MODAL_LEDGER_MIGRATION_REQUIRED";
  readonly status = 503;

  constructor() {
    super("Modal usage ledger is unavailable. Apply supabase/migrations/20261225120000_modal_ai_video_ledger.sql in the Supabase SQL Editor.");
    this.name = "ModalLedgerUnavailableError";
  }
}

export class ModalBudgetConfigurationError extends Error {
  readonly code = "MODAL_BUDGET_CONFIGURATION_MISSING";
  readonly status = 503;

  constructor() {
    super("Server-side Supabase service-role configuration is missing for the Modal budget ledger.");
    this.name = "ModalBudgetConfigurationError";
  }
}

function roundUsd(value: number): number {
  return Math.round((value + Number.EPSILON) * 10_000) / 10_000;
}

/** UTC month boundary, matching Modal's UTC billing month. */
export function utcModalMonthKey(date: Date = new Date()): string {
  if (!(date instanceof Date) || !Number.isFinite(date.getTime())) {
    throw new TypeError("A valid Date is required for the Modal month key.");
  }
  return `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, "0")}`;
}

function positiveInteger(value: number, label: string): void {
  if (!Number.isInteger(value) || value <= 0) {
    throw new RangeError(`${label} must be a positive integer.`);
  }
}

/**
 * Estimate beat counts and GPU-only spend. Durations are 1–10 minutes; one
 * generated beat is planned per five seconds of final video. hook_only uses
 * the first two beats, hybrid uses every other beat, and full_cinema generates
 * every beat. Remaining beats are intended for non-AI visuals in later phases.
 */
export function estimateModalVideo(input: ModalEstimateInput): ModalVideoEstimate {
  positiveInteger(input.durationMinutes, "durationMinutes");
  if (input.durationMinutes > 10) throw new RangeError("durationMinutes must be between 1 and 10.");
  if (input.quality !== "eco_480p" && input.quality !== "balanced" && input.quality !== "hd_720p") {
    throw new TypeError("quality must be eco_480p, balanced, or hd_720p.");
  }
  if (input.mode !== "hook_only" && input.mode !== "hybrid" && input.mode !== "full_cinema") {
    throw new TypeError("mode must be hook_only, hybrid, or full_cinema.");
  }
  const gpuType = input.gpuType ?? "L40S";
  if (gpuType !== "L40S") throw new TypeError("gpuType must be L40S.");

  const effectiveSeconds = typeof input.durationSeconds === "number" && Number.isFinite(input.durationSeconds) && input.durationSeconds >= 15
    ? Math.min(600, Math.round(input.durationSeconds))
    : input.durationMinutes * 60;
  const totalBeats = Math.ceil(effectiveSeconds / MODAL_BEAT_SECONDS);
  const aiBeats = input.aiBeatCount === undefined
    ? input.mode === "hook_only"
      ? Math.min(totalBeats, 2)
      : input.mode === "hybrid"
        ? Math.ceil(totalBeats / 2)
        : totalBeats
    : input.aiBeatCount;
  if (!Number.isInteger(aiBeats) || aiBeats < 0 || aiBeats > totalBeats) {
    throw new RangeError("aiBeatCount must be an integer between zero and the video's beat count.");
  }
  const containers = adaptiveModalContainerCount(aiBeats);
  const gpuSeconds = aiBeats * MODAL_L40S_SECONDS_PER_CLIP[input.quality] +
    containers * MODAL_CONTAINER_COLD_START_SECONDS;
  const estimatedUsd = roundUsd(gpuSeconds * MODAL_L40S_GPU_RATE_USD_PER_SEC);
  const reservedUsd = roundUsd(estimatedUsd * RESERVATION_SAFETY_MULTIPLIER);
  const dimensions = MODAL_QUALITY_DIMENSIONS[input.quality];
  const { width, height } = input.format === "9:16" && dimensions.portrait
    ? dimensions.portrait : dimensions;

  return {
    duration_minutes: input.durationMinutes,
    quality: input.quality,
    mode: input.mode,
    gpu_type: gpuType,
    width,
    height,
    fps: MODAL_VIDEO_FPS,
    frames_per_beat: MODAL_FRAMES_PER_BEAT,
    total_beats: totalBeats,
    ai_beats: aiBeats,
    containers,
    gpu_seconds: gpuSeconds,
    estimated_usd: estimatedUsd,
    reserved_usd: reservedUsd,
  };
}

/** Estimate active speaking seconds from a dialogue script/prompt (at ~150 WPM). */
export function estimatePodcastSpeakingSeconds(scriptOrPrompt: string, fallbackMinutes = 3): number {
  const cleaned = String(scriptOrPrompt || "")
    .replace(/\[(?:ASSET|DISPLAY|TALK)[^\]]*\]/gi, " ")
    .replace(/^(?:HOST_[AB]|Host\s+[AB]|Speaker\s+[AB12])\s*[:\-–—]/gim, " ")
    .trim();
  const words = cleaned ? cleaned.split(/\s+/).filter(Boolean).length : 0;
  // Short topic prompts (< 25 words) use fallbackMinutes; real scripts compute exact WPM runtime.
  if (words < 25) return Math.max(30, Math.round(fallbackMinutes * 60));
  return Math.max(15, Math.round((words / 150) * 60));
}

/** Estimate budget-safe MuseTalk v1.5 GPU seconds and USD cost on L4 (or T4 fallback). */
export function estimateMuseTalkLipSync(input: MuseTalkEstimateInput): MuseTalkEstimate {
  const gpuType: MuseTalkGpuType = input.gpuType === "T4" ? "T4" : "L4";
  const rate = gpuType === "T4" ? MODAL_T4_GPU_RATE_USD_PER_SEC : MODAL_L4_GPU_RATE_USD_PER_SEC;
  const perMinuteUsd = roundUsd(60 * MUSETALK_GPU_SEC_PER_SPEAKING_SEC * rate);

  let rawSpeaking = 0;
  if (typeof input.talkingBeatCount === "number" && Number.isFinite(input.talkingBeatCount) && input.talkingBeatCount > 0) {
    rawSpeaking = Math.max(0, input.talkingBeatCount) * MODAL_BEAT_SECONDS;
  } else if (typeof input.speakingSeconds === "number" && Number.isFinite(input.speakingSeconds)) {
    rawSpeaking = Math.max(0, input.speakingSeconds);
  } else if (typeof input.scriptWordCount === "number" && Number.isFinite(input.scriptWordCount)) {
    rawSpeaking = Math.max(0, (input.scriptWordCount / 150) * 60);
  }

  const visibleRatio = input.visibleHostRatio === undefined
    ? 0.85
    : Math.max(0, Math.min(1, Number(input.visibleHostRatio)));
  const visibleSpeaking = Math.round(rawSpeaking * visibleRatio * 100) / 100;
  if (visibleSpeaking <= 0) {
    return {
      speaking_seconds: Math.round(rawSpeaking * 100) / 100,
      visible_speaking_seconds: 0,
      gpu_type: gpuType,
      gpu_seconds: 0,
      estimated_usd: 0,
      reserved_usd: 0,
      per_speaking_minute_usd: perMinuteUsd,
    };
  }

  const coldStart = input.includeColdStart === false ? 0 : MUSETALK_COLD_START_SECONDS;
  const gpuSeconds = Math.round((visibleSpeaking * MUSETALK_GPU_SEC_PER_SPEAKING_SEC + coldStart) * 1000) / 1000;
  const estimatedUsd = roundUsd(gpuSeconds * rate);
  const reservedUsd = roundUsd(estimatedUsd * RESERVATION_SAFETY_MULTIPLIER);
  return {
    speaking_seconds: Math.round(rawSpeaking * 100) / 100,
    visible_speaking_seconds: visibleSpeaking,
    gpu_type: gpuType,
    gpu_seconds: gpuSeconds,
    estimated_usd: estimatedUsd,
    reserved_usd: reservedUsd,
    per_speaking_minute_usd: perMinuteUsd,
  };
}

/** Pure gate logic, also used to test warning/block/fallback thresholds. */
export function decideModalBudget(
  monthlyUsageUsd: number,
  reservationUsd: number,
  aiFallbackOnCap: boolean,
): ModalBudgetDecision {
  if (!Number.isFinite(monthlyUsageUsd) || monthlyUsageUsd < 0 || !Number.isFinite(reservationUsd) || reservationUsd < 0) {
    throw new RangeError("Modal usage and reservation must be finite non-negative USD amounts.");
  }
  const usage = roundUsd(monthlyUsageUsd);
  const reservation = roundUsd(reservationUsd);
  const projected = roundUsd(usage + reservation);
  const warning = projected >= MODAL_SOFT_WARNING_USD;
  const cap = Math.min(MODAL_APP_HARD_CAP_USD, MODAL_PLATFORM_CAP_USD);
  if (projected > cap) {
    return {
      allowed: false,
      action: aiFallbackOnCap ? "fallback" : "block",
      monthly_usage_usd: usage,
      reservation_usd: reservation,
      projected_usage_usd: projected,
      remaining_usd: roundUsd(Math.max(0, cap - usage)),
      warning,
      reason: aiFallbackOnCap
        ? "Modal AI budget cap reached; downgrade this request to non-AI visuals."
        : "Modal AI budget cap reached; this request is blocked.",
    };
  }
  return {
    allowed: true,
    action: warning ? "warn" : "allow",
    monthly_usage_usd: usage,
    reservation_usd: reservation,
    projected_usage_usd: projected,
    remaining_usd: roundUsd(Math.max(0, cap - projected)),
    warning,
  };
}

/**
 * Sum reservations once per request_id. The database's partial unique index is
 * authoritative; de-duplicating here keeps reads conservative if old/manual
 * rows predate that index or a test fixture contains a duplicate.
 */
export function monthlySpendFromRows(rows: ModalLedgerRow[]): number {
  const unique = new Map<string, number>();
  let anonymousTotal = 0;
  for (const row of rows) {
    const actual = row.actual_usd == null ? NaN : Number(row.actual_usd);
    const estimated = row.estimated_usd == null ? NaN : Number(row.estimated_usd);
    const amount = Number.isFinite(actual) ? actual : Number.isFinite(estimated) ? estimated : 0;
    if (row.request_id) unique.set(row.request_id, Math.max(unique.get(row.request_id) ?? 0, amount));
    else anonymousTotal += amount;
  }
  return roundUsd([...unique.values()].reduce((sum, amount) => sum + amount, anonymousTotal));
}

export function monthlyPendingFromRows(rows: ModalLedgerRow[]): number {
  return monthlySpendFromRows(rows.filter(row => row.status === "reserved" || row.status === "pending"));
}

export function monthlyPendingRowsFromRows(rows: ModalLedgerRow[]): number {
  return rows.filter(row => row.status === "reserved" || row.status === "pending").length;
}

function createModalAdminClient(): SupabaseClient {
  if (typeof window !== "undefined") throw new Error("Modal budget admin access is server-only.");
  const url = runtimeEnv("SUPABASE_URL") || runtimeEnv("NEXT_PUBLIC_SUPABASE_URL");
  const key = runtimeEnv("SUPABASE_SERVICE_ROLE_KEY") || runtimeEnv("SUPABASE_SECRET_KEY");
  if (!url || !key) throw new ModalBudgetConfigurationError();
  return createClient(url, key, {
    auth: { autoRefreshToken: false, persistSession: false },
  });
}

function isMissingLedger(error: unknown): boolean {
  const value = error as { code?: string; message?: string } | null;
  return value?.code === "42P01" || value?.code === "PGRST205" || value?.code === "PGRST202" ||
    /modal_usage_ledger|reserve_modal_usage/i.test(String(value?.message || "")) &&
      /not found|does not exist|schema cache|could not find/i.test(String(value?.message || ""));
}

function throwLedgerError(error: unknown): never {
  if (isMissingLedger(error)) throw new ModalLedgerUnavailableError();
  if (error instanceof Error) throw error;
  const value = error as { code?: string; message?: string; details?: string } | null;
  const summary = sanitizeUpstreamError([value?.code, value?.message, value?.details].filter(Boolean).join(": "), 240);
  throw new Error(summary ? `Modal usage ledger request failed (${summary}).` : "Modal usage ledger request failed.");
}

/** Server-only read; defaults to a Supabase service-role admin client. */
export async function getMonthlyModalUsage(
  client: SupabaseClient = createModalAdminClient(),
  now: Date = new Date(),
): Promise<MonthlyModalUsage> {
  const monthKey = utcModalMonthKey(now);
  const rows: ModalLedgerRow[] = [];
  for (let offset = 0; ; offset += 1000) {
    const result = await client.from("modal_usage_ledger")
      .select("id,month_key,request_id,estimated_usd,actual_usd,status")
      .eq("month_key", monthKey)
      .order("created_at", { ascending: true })
      .range(offset, offset + 999);
    if (result.error) throwLedgerError(result.error);
    const page = (result.data || []) as ModalLedgerRow[];
    rows.push(...page);
    if (page.length < 1000) break;
  }
  return { month_key: monthKey, total_usd: monthlySpendFromRows(rows), pending_usd: monthlyPendingFromRows(rows),
    pending_rows: monthlyPendingRowsFromRows(rows), rows: rows.length };
}

export type ModalBudgetGateInput = ModalEstimateInput & {
  requestId: string;
  videoId?: string | null;
  ai_fallback_on_cap: boolean;
};

export type ModalBudgetGateResult = ModalBudgetDecision & {
  month_key: string;
  estimate: ModalVideoEstimate;
  duplicate_reservation: boolean;
  reservation_id?: string;
};

/**
 * Preflight and atomically reserve a request using the server-only Supabase
 * service role. The SQL RPC serializes reservations per UTC month and uses the
 * unique request_id index to keep retries idempotent.
 */
export async function evaluateModalBudgetGate(
  input: ModalBudgetGateInput,
  client: SupabaseClient = createModalAdminClient(),
  now: Date = new Date(),
): Promise<ModalBudgetGateResult> {
  if (typeof input.requestId !== "string" || !input.requestId.trim() || input.requestId.length > 200) {
    throw new TypeError("requestId must contain 1–200 characters.");
  }
  const estimate = estimateModalVideo(input);
  const monthKey = utcModalMonthKey(now);
  const usage = await getMonthlyModalUsage(client, now);
  const decision = decideModalBudget(usage.total_usd, estimate.reserved_usd, input.ai_fallback_on_cap);
  // The RPC is authoritative and must see retries even when the preflight sum
  // already reaches the cap; it can recognize an existing idempotent request.
  const result = await client.rpc("reserve_modal_usage", {
    p_month_key: monthKey,
    p_request_id: input.requestId,
    p_video_id: input.videoId || null,
    p_gpu_type: estimate.gpu_type,
    p_gpu_seconds: estimate.gpu_seconds,
    p_estimated_usd: estimate.reserved_usd,
    p_hard_cap_usd: Math.min(MODAL_APP_HARD_CAP_USD, MODAL_PLATFORM_CAP_USD),
  });
  if (result.error) throwLedgerError(result.error);
  const row = Array.isArray(result.data) ? result.data[0] as {
    allowed?: boolean; reservation_id?: string | null; projected_usd?: number | string; duplicate?: boolean;
  } | undefined : undefined;
  if (!row) throw new Error("Modal budget reservation returned no result.");
  const projected = Number(row.projected_usd);
  if (row.allowed !== true) {
    const raced = decideModalBudget(usage.total_usd, estimate.reserved_usd, input.ai_fallback_on_cap);
    return {
      ...raced,
      allowed: false,
      action: input.ai_fallback_on_cap ? "fallback" : "block",
      projected_usage_usd: Number.isFinite(projected) ? roundUsd(projected) : raced.projected_usage_usd,
      remaining_usd: roundUsd(Math.max(0, MODAL_APP_HARD_CAP_USD - usage.total_usd)),
      reason: input.ai_fallback_on_cap
        ? "A concurrent Modal reservation reached the cap; downgrade this request to non-AI visuals."
        : "A concurrent Modal reservation reached the cap; this request is blocked.",
      month_key: monthKey,
      estimate,
      duplicate_reservation: false,
    };
  }

  const projectedUsage = Number.isFinite(projected) ? roundUsd(projected) : decision.projected_usage_usd;
  const warning = projectedUsage >= MODAL_SOFT_WARNING_USD;
  return {
    ...decision,
    action: warning ? "warn" : "allow",
    monthly_usage_usd: row.duplicate ? usage.total_usd : usage.total_usd,
    projected_usage_usd: projectedUsage,
    remaining_usd: roundUsd(Math.max(0, MODAL_APP_HARD_CAP_USD - projectedUsage)),
    warning,
    month_key: monthKey,
    estimate,
    duplicate_reservation: row.duplicate === true,
    ...(row.reservation_id ? { reservation_id: row.reservation_id } : {}),
  };
}
