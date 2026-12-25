import { createClient, type SupabaseClient } from "@supabase/supabase-js";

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

export type ModalGpuType = "L40S" | "H100";
export type ModalQuality = "eco_480p" | "hd_720p";
export type ModalCinemaMode = "hook_only" | "hybrid" | "full_cinema";

/**
 * UNVERIFIED DEFAULTS for estimating GPU-only generation cost. The GPU rates
 * match the Modal public rate card inspected on 2026-12-25, but can change and
 * do not include CPU, memory, or other billed resources. Replace/calibrate in
 * Phase 2 using the owner's measured benchmark results.
 */
export const UNVERIFIED_DEFAULT_GPU_RATES_USD_PER_SEC: Record<ModalGpuType, number> = {
  L40S: 0.000553,
  H100: 0.001192,
};

/**
 * UNVERIFIED GPU wall-time assumptions per five-second, 121-frame clip.
 * These are planning placeholders, not observed performance measurements.
 */
export const UNVERIFIED_DEFAULT_SEC_PER_CLIP: Record<ModalQuality, Record<ModalGpuType, number>> = {
  eco_480p: { L40S: 75, H100: 45 },
  hd_720p: { L40S: 240, H100: 150 },
};

export type ModalEstimateInput = {
  durationMinutes: number;
  quality: ModalQuality;
  mode: ModalCinemaMode;
  gpuType?: ModalGpuType;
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
  if (input.quality !== "eco_480p" && input.quality !== "hd_720p") {
    throw new TypeError("quality must be eco_480p or hd_720p.");
  }
  if (input.mode !== "hook_only" && input.mode !== "hybrid" && input.mode !== "full_cinema") {
    throw new TypeError("mode must be hook_only, hybrid, or full_cinema.");
  }
  const gpuType = input.gpuType ?? "L40S";
  if (gpuType !== "L40S" && gpuType !== "H100") throw new TypeError("gpuType must be L40S or H100.");

  const totalBeats = Math.ceil((input.durationMinutes * 60) / MODAL_BEAT_SECONDS);
  const aiBeats = input.mode === "hook_only"
    ? Math.min(totalBeats, 2)
    : input.mode === "hybrid"
      ? Math.ceil(totalBeats / 2)
      : totalBeats;
  const gpuSeconds = aiBeats * UNVERIFIED_DEFAULT_SEC_PER_CLIP[input.quality][gpuType];
  const estimatedUsd = roundUsd(gpuSeconds * UNVERIFIED_DEFAULT_GPU_RATES_USD_PER_SEC[gpuType]);
  const reservedUsd = roundUsd(estimatedUsd * RESERVATION_SAFETY_MULTIPLIER);
  const geometry = input.quality === "eco_480p"
    ? { width: 832, height: 480 }
    : { width: 1280, height: 704 };

  return {
    duration_minutes: input.durationMinutes,
    quality: input.quality,
    mode: input.mode,
    gpu_type: gpuType,
    ...geometry,
    fps: MODAL_VIDEO_FPS,
    frames_per_beat: MODAL_FRAMES_PER_BEAT,
    total_beats: totalBeats,
    ai_beats: aiBeats,
    gpu_seconds: gpuSeconds,
    estimated_usd: estimatedUsd,
    reserved_usd: reservedUsd,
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

function createModalAdminClient(): SupabaseClient {
  if (typeof window !== "undefined") throw new Error("Modal budget admin access is server-only.");
  const url = process.env.SUPABASE_URL || process.env.NEXT_PUBLIC_SUPABASE_URL || "";
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_SECRET_KEY || "";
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
  throw error instanceof Error ? error : new Error("Modal usage ledger request failed.");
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
  return { month_key: monthKey, total_usd: monthlySpendFromRows(rows), rows: rows.length };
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
  if (!decision.allowed) {
    return { ...decision, month_key: monthKey, estimate, duplicate_reservation: false };
  }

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
