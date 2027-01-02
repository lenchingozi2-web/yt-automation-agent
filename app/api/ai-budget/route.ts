import { NextResponse } from "next/server";
import {
  MODAL_APP_HARD_CAP_USD,
  MODAL_FREE_CREDIT_USD,
  MODAL_PLATFORM_CAP_USD,
  MODAL_SOFT_WARNING_USD,
  estimateModalVideo,
  estimateMuseTalkLipSync,
  getMonthlyModalUsage,
} from "@/src/lib/studio-ai-budget";
import { errorResponse, statusFor, studioContext } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";

function remainingVideos(remainingUsd: number, durationMinutes: 1 | 10, quality: "eco_480p" | "balanced" | "hd_720p") {
  const estimate = estimateModalVideo({ durationMinutes, quality, mode: "full_cinema" });
  return { count: Math.floor((remainingUsd + Number.EPSILON) / estimate.reserved_usd),
    estimated_reserved_usd_each: estimate.reserved_usd };
}

export async function GET(request: Request) {
  try {
    const { client } = await studioContext(request);
    const usage = await getMonthlyModalUsage(client);
    const safeCap = Math.min(MODAL_APP_HARD_CAP_USD, MODAL_PLATFORM_CAP_USD);
    const remaining = Math.max(0, Math.round((safeCap - usage.total_usd + Number.EPSILON) * 10_000) / 10_000);
    const lipsyncPerMin = estimateMuseTalkLipSync({ speakingSeconds: 60, visibleHostRatio: 1, includeColdStart: false }).per_speaking_minute_usd;
    const remainingLipsyncMinutes = lipsyncPerMin > 0 ? Math.floor((remaining + Number.EPSILON) / lipsyncPerMin) : 0;
    return NextResponse.json({
      month_key_utc: usage.month_key,
      monthly_spend_usd: Math.max(0, Math.round((usage.total_usd - usage.pending_usd + Number.EPSILON) * 10_000) / 10_000),
      monthly_committed_usd: usage.total_usd,
      pending_reservations_usd: usage.pending_usd,
      pending_reservation_rows: usage.pending_rows,
      remaining_safe_budget_usd: remaining,
      app_hard_cap_usd: MODAL_APP_HARD_CAP_USD,
      platform_cap_usd: MODAL_PLATFORM_CAP_USD,
      starter_credit_usd: MODAL_FREE_CREDIT_USD,
      soft_warning_usd: MODAL_SOFT_WARNING_USD,
      soft_warning: usage.total_usd >= MODAL_SOFT_WARNING_USD,
      lipsync_per_speaking_minute_usd: lipsyncPerMin,
      estimated_remaining_lipsync_minutes: remainingLipsyncMinutes,
      estimated_remaining_videos: {
        one_minute: {
          eco_480p: remainingVideos(remaining, 1, "eco_480p"),
          cinema_720p: remainingVideos(remaining, 1, "hd_720p"),
        },
        ten_minute: {
          eco_480p: remainingVideos(remaining, 10, "eco_480p"),
          cinema_720p: remainingVideos(remaining, 10, "hd_720p"),
        },
      },
    }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return NextResponse.json(errorResponse(error), { status: statusFor(error), headers: { "Cache-Control": "no-store" } });
  }
}
