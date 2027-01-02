import { NextResponse } from "next/server";
import { enrichImportedDraft } from "@/src/lib/studio-research";
import { normalizeDraft } from "@/src/lib/studio";
import { MAX_VIDEO_SCENES, validAiCinemaDuration } from "@/src/lib/studio-limits";
import { studioContext, requestObject, errorResponse, statusFor, StudioRequestError } from "@/src/lib/studio-server";
import { evaluateModalBudgetGate } from "@/src/lib/studio-ai-budget";
import { directAiCinema } from "@/src/lib/studio-ai-director";
import { modalRequestId } from "@/src/lib/studio-ai-request";
import { matchCustomVideoDraftServer } from "@/src/lib/studio-custom-match-server";
import type { AiCinemaStrategy, AiVideoTier } from "@/src/lib/studio";

export const dynamic = "force-dynamic";
export const maxDuration = 300;

export async function POST(request: Request) {
  try {
    const { client, userId } = await studioContext(request);
    const body = await requestObject(request);
    const raw = body.draft as {scenes?: unknown[]} | undefined;
    if(!raw || !Array.isArray(raw.scenes) || !raw.scenes.length || raw.scenes.length > MAX_VIDEO_SCENES)
      throw new StudioRequestError("Invalid imported scenes.",400);
    if(JSON.stringify(raw).length > 600000)throw new StudioRequestError("Imported draft is too large.",400);
    let draft=normalizeDraft(raw);
    const notes=Array.isArray(body.notes)?body.notes.filter((n): n is string=>typeof n==="string").slice(0,20):[];
    // Keep original content, including exact narration and optional chapter metadata.
    if(draft.scenes.length !== raw.scenes.length)throw new StudioRequestError("Import scenes could not be preserved.",400);
    const originalNarration = draft.scenes.map(scene => scene.narration);
    const aiCinemaMode = draft.ai_cinema_mode === true && draft.custom_creation !== true && draft.podcast_mode !== true;
    let aiBudgetNote = "";
    let aiSettings: { quality: AiVideoTier; strategy: AiCinemaStrategy; includePresenter: boolean } | undefined;
    if (aiCinemaMode) {
      if (!validAiCinemaDuration(draft.duration_seconds)) throw new StudioRequestError("AI Cinema supports durations from 15 seconds to 10 minutes.", 400);
      const quality: AiVideoTier = draft.ai_video_tier === "hd_720p" ? "hd_720p" : draft.ai_video_tier === "balanced" ? "balanced" : "eco_480p";
      const strategy: AiCinemaStrategy = draft.ai_strategy === "hook_only" || draft.ai_strategy === "hybrid" || draft.ai_strategy === "full_cinema" ? draft.ai_strategy : "full_cinema";
      const includePresenter = draft.ai_include_presenter === true;
      aiSettings = { quality, strategy, includePresenter };
      const gate = await evaluateModalBudgetGate({ durationMinutes: Math.max(1, Math.ceil(draft.duration_seconds / 60)), durationSeconds: draft.duration_seconds, quality, mode: strategy, format: draft.format,
        requestId: modalRequestId("import", userId, body.requestId, { title: draft.title, duration: draft.duration_seconds,
          scenes: draft.scenes.map(scene => scene.narration), quality, strategy }),
        ai_fallback_on_cap: draft.ai_fallback_on_cap !== false }, client);
      if (!gate.allowed && gate.action === "block") {
        throw new StudioRequestError("AI Cinema is unavailable because the $26.50 monthly safe budget would be exceeded. Disable AI Cinema or enable fallback to continue with non-AI visuals.", 402);
      }
      if (!gate.allowed) {
        draft = { ...draft, ai_cinema_mode: false, ai_style_bible: "", scenes: draft.scenes.map(scene => ({ ...scene, ai_beats: undefined })) };
        aiSettings = undefined;
        aiBudgetNote = "The monthly Modal safe budget cap was reached; imported scenes will use non-AI visuals instead.";
      } else if (gate.warning) aiBudgetNote = "Modal usage is at or above the $22 soft-warning threshold; this request was reserved under the $26.50 safe cap.";
    }
    const enriched = await enrichImportedDraft(draft, notes);
    enriched.draft = { ...enriched.draft, thumbnail_mode: draft.thumbnail_mode };
    if (aiSettings) enriched.draft = await directAiCinema({ ...enriched.draft, ai_cinema_mode: true,
      ai_video_tier: aiSettings.quality, ai_strategy: aiSettings.strategy, ai_style_bible: draft.ai_style_bible || "",
      ai_include_presenter: aiSettings.includePresenter, verbatim_script: true, thumbnail_mode: draft.thumbnail_mode }, aiSettings);
    if (enriched.draft.custom_creation === true && enriched.draft.podcast_mode !== true) {
      const matched = await matchCustomVideoDraftServer(client, enriched.draft);
      enriched.draft = { ...matched.draft, thumbnail_mode: draft.thumbnail_mode };
    }
    if (enriched.draft.scenes.length !== originalNarration.length ||
        enriched.draft.scenes.some((scene, index) => scene.narration !== originalNarration[index])) {
      throw new StudioRequestError("Imported narration could not be preserved verbatim.", 400);
    }
    if (aiBudgetNote) enriched.notes = [...enriched.notes, aiBudgetNote];
    return NextResponse.json({ok:true,...enriched});
  } catch(error) {
    return NextResponse.json(errorResponse(error),{status:statusFor(error)});
  }
}
