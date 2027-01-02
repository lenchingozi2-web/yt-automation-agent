import { NextResponse } from "next/server";
import { normalizeDraft, normalizeVideo, toSafeMessage } from "@/src/lib/studio";
import { researchedDraft } from "@/src/lib/studio-research";
import { MAX_VIDEO_SECONDS, MIN_AI_CINEMA_SECONDS, validVideoDuration } from "@/src/lib/studio-limits";
import { getResearchIdea, markBriefingQueued, queueBriefingResearch } from "@/src/lib/studio-briefing";
import { archivedUpload, dispatchStudioWorker, errorResponse, findVideo, jobIdOf, notifyQuotaWarning, quotaOf, recentTitles, requestObject, safeInsertVideo, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";
import { evaluateModalBudgetGate } from "@/src/lib/studio-ai-budget";
import { directAiCinema } from "@/src/lib/studio-ai-director";
import { modalRequestId } from "@/src/lib/studio-ai-request";
import { buildVerbatimAiCinemaDraft, looksLikePastedNarration } from "@/src/lib/studio-import";
import type { AiCinemaStrategy, AiVideoTier, Draft } from "@/src/lib/studio";
import { validAiCinemaDuration } from "@/src/lib/studio-limits";
import type { ClipAudioMode, CustomVideoTemplate, FootageFillMode } from "@/src/lib/custom-video-templates";
import { normalizeCustomFillMode, toLegacyFootageFillMode } from "@/src/lib/studio-custom-match";
import { matchCustomVideoDraftServer } from "@/src/lib/studio-custom-match-server";

export const maxDuration = 300;
export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  let stage = "auth";
  try {
    const { client, userId } = await studioContext(request);
    stage = "validate";
    const body = await requestObject(request);
    const autoRender = body.autoRender === true;
    const podcastMode = body.podcast_mode === true;
    const customCreation = body.custom_creation === true && !podcastMode;
    const storyId = jobIdOf(body.researchIdeaId);
    if (body.researchIdeaId !== undefined && !storyId) throw new StudioRequestError("Choose a valid briefing story.", 400);
    const prompt = typeof body.prompt === "string" ? body.prompt.trim() : "";
    if (!storyId && (prompt.length < 3 || prompt.length > 4000)) return NextResponse.json({ ok: false, stage, error: "Enter a topic between 3 and 4000 characters." }, { status: 400 });
    const requestId = storyId || jobIdOf(body.requestId);
    if (requestId && await archivedUpload(client, requestId)) throw new StudioRequestError("This production was already uploaded to YouTube.", 409);
    if (autoRender) {
      const existing = requestId ? await findVideo(client, requestId) : null;
      if (existing) {
        // A client may retry after the response was lost; never create a duplicate.
        // Reconcile the briefing marker and wake a still-pending production.
        if (storyId) await markBriefingQueued(client, storyId);
        const dispatch = existing.status === "pending" ? await dispatchStudioWorker() : undefined;
        return NextResponse.json({ ok: true, message: "This production is already queued.", draft: normalizeDraft(existing),
          video: normalizeVideo(existing), note: dispatch?.note });
      }
      const quota = await quotaOf(client);
      if (quota.used >= quota.limit) {
        await notifyQuotaWarning(quota.used, quota.limit);
        return NextResponse.json({ ok: false, stage: "quota", error: "Daily production allowance reached. You can retry existing failed videos." }, { status: 429 });
      }
    }
    const aiCinemaMode = body.ai_cinema_mode === true && !customCreation && !podcastMode && !storyId;
    if (storyId && !podcastMode && !validVideoDuration(body.duration)) throw new StudioRequestError("Select a video length between 1 and 30 minutes before drafting this story.", 400);
    const seconds = podcastMode
      ? Math.max(60, Math.round(Number(body.duration) || 60))
      : aiCinemaMode
        ? Math.round(Math.max(MIN_AI_CINEMA_SECONDS, Math.min(600, Number(body.duration) || 60)))
        : Math.round(Math.max(60, Math.min(MAX_VIDEO_SECONDS, Number(body.duration) || 180)));
    if (aiCinemaMode && !validAiCinemaDuration(seconds)) throw new StudioRequestError("AI Cinema supports durations from 15 seconds to 10 minutes.", 400);
    const format = body.format === "9:16" ? "9:16" : "16:9";
    stage = "research";
    const story = storyId ? await getResearchIdea(client, storyId) : undefined;
    const brief = story ? "Create a video script from this story. Naturally cite its references in the voiceover and append the exact URLs to the YouTube description." : prompt;
    if (story && autoRender) {
      stage = "queue";
      const saved = await queueBriefingResearch(client, userId, story, seconds, format);
      await markBriefingQueued(client, story.id);
      const dispatch = await dispatchStudioWorker();
      return NextResponse.json({ ok: true, video: normalizeVideo(saved),
        message: "Video preparation queued from completed daily research.", note: dispatch.note }, { status: 202 });
    }
    const customFillMode = customCreation
      ? normalizeCustomFillMode(body.custom_fill_mode, body.footage_fill_mode || (body.template && typeof body.template === "object" ? (body.template as Record<string, unknown>).footage_fill_mode : undefined))
      : undefined;
    const thumbnailMode = body.thumbnail_mode === "video_frame" ? "video_frame" : "brand";
    const podcastCutawayMode =
      body.podcast_cutaway_mode === "verified_only" ||
      body.podcast_cutaway_mode === "hosts_only" ||
      body.podcast_cutaway_mode === "sparse_cutaways"
        ? body.podcast_cutaway_mode
        : "verified_and_pixabay";
    const podcastDisplayMode =
      body.podcast_display_mode === "popup_callout" || body.podcast_display_mode === "detail_pip"
        ? body.podcast_display_mode
        : "showcase_panel";
    const researchWarnings: string[] = [];
    const podcastLipsyncEnabled = podcastMode ? body.lipsync_enabled !== false : false;
    const preserveVerbatimAiScript = aiCinemaMode && !story && (body.verbatim_script === true || (body.verbatim_script !== false && looksLikePastedNarration(prompt)));
    const baseDraft: Draft = preserveVerbatimAiScript
      ? buildVerbatimAiCinemaDraft(prompt, {
          format,
          durationSeconds: seconds,
          title: typeof body.title === "string" ? body.title : undefined,
        })
      : await researchedDraft(
          brief,
          seconds,
          format,
          await recentTitles(client),
          story,
          podcastMode || ((customCreation || aiCinemaMode) && body.skip_source_verification === true),
          podcastMode ? { softEvidenceCheck: true, podcastDialogue: true, onWarning: (message) => researchWarnings.push(message) } : undefined,
        );
    const verbatimNarrationSnapshot = preserveVerbatimAiScript ? baseDraft.scenes.map((scene) => scene.narration) : null;
    let draft: Draft = { ...baseDraft,
      thumbnail_mode: thumbnailMode,
      custom_creation: body.custom_creation === true || body.podcast_mode === true,
      podcast_mode: podcastMode,
      podcast_cutaway_mode: podcastMode ? podcastCutawayMode : "hosts_only",
      podcast_display_mode: podcastMode ? podcastDisplayMode : "showcase_panel",
      podcast_script_mode: podcastMode ? "dual_kokoro" : undefined,
      lipsync_enabled: podcastLipsyncEnabled,
      ...(podcastMode && typeof body.host_a_voice === "string" ? { host_a_voice: body.host_a_voice } : {}),
      ...(podcastMode && typeof body.host_b_voice === "string" ? { host_b_voice: body.host_b_voice } : {}),
      ...(podcastMode ? { show_captions: true } : {}),
      template: customCreation && body.template && typeof body.template === "object" ? body.template as CustomVideoTemplate : undefined,
      clip_audio_mode: customCreation && ["keep_native", "replace_tts", "hybrid"].includes(String(body.clip_audio_mode)) ? body.clip_audio_mode as ClipAudioMode : undefined,
      custom_fill_mode: customFillMode,
      footage_fill_mode: customCreation
        ? (["custom_only", "auto_fill_shortage", "augment_scenes"].includes(String(body.footage_fill_mode))
          ? body.footage_fill_mode as FootageFillMode
          : toLegacyFootageFillMode(customFillMode!))
        : undefined };
    if (customCreation) {
      stage = "custom_match";
      const matched = await matchCustomVideoDraftServer(client, draft, customFillMode);
      draft = matched.draft;
    }
    let aiBudgetNote = "";
    if (aiCinemaMode) {
      stage = "ai_budget";
      const quality: AiVideoTier = body.ai_video_tier === "hd_720p" || body.ai_video_tier === "cinema"
        ? "hd_720p"
        : body.ai_video_tier === "balanced"
          ? "balanced"
          : "eco_480p";
      const strategy: AiCinemaStrategy = body.ai_strategy === "hook_only" || body.ai_strategy === "hybrid" || body.ai_strategy === "full_cinema"
        ? body.ai_strategy
        : "full_cinema";
      const fallbackOnCap = body.ai_fallback_on_cap !== false;
      const includePresenter = body.ai_include_presenter === true;
      const aiLipsyncEnabled = body.ai_lipsync_enabled === true;
      const suppliedStyleBible = typeof body.ai_style_bible === "string" ? body.ai_style_bible.trim().slice(0, 5000) : "";
      const gate = await evaluateModalBudgetGate({ durationMinutes: Math.max(1, Math.ceil(seconds / 60)), durationSeconds: seconds, quality, mode: strategy, format,
        requestId: modalRequestId("generate", userId, requestId, { prompt, seconds, format, quality, strategy }),
        videoId: requestId || null, ai_fallback_on_cap: fallbackOnCap }, client);
      if (!gate.allowed && gate.action === "block") {
        throw new StudioRequestError("AI Cinema is unavailable because the $26.50 monthly safe budget would be exceeded. Disable AI Cinema or enable fallback to continue with non-AI visuals.", 402);
      }
      if (!gate.allowed) {
        draft = { ...draft, ai_cinema_mode: false, ai_video_tier: quality, ai_strategy: strategy,
          ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter, ai_lipsync_enabled: false, ai_style_bible: "",
          scenes: draft.scenes.map(scene => ({ ...scene, ai_beats: undefined })) };
        aiBudgetNote = "The monthly Modal safe budget cap was reached; this draft will use non-AI visuals instead.";
      } else {
        stage = "ai_direction";
        draft = await directAiCinema({ ...draft, ai_cinema_mode: true, ai_video_tier: quality, ai_strategy: strategy,
          ai_style_bible: suppliedStyleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter,
          ai_lipsync_enabled: aiLipsyncEnabled, ...(preserveVerbatimAiScript ? { verbatim_script: true } : {}) }, { tier: quality, strategy, includePresenter, aiLipsyncEnabled });
        if (verbatimNarrationSnapshot && (draft.scenes.length !== verbatimNarrationSnapshot.length ||
            draft.scenes.some((scene, idx) => scene.narration !== verbatimNarrationSnapshot[idx]))) {
          throw new StudioRequestError("Pasted AI Cinema narration could not be preserved verbatim.", 500);
        }
        if (gate.warning) aiBudgetNote = "Modal usage is at or above the $22 soft-warning threshold; this request was reserved under the $26.50 safe cap.";
      }
    }
    const combinedNote = [aiBudgetNote, ...researchWarnings].filter(Boolean).join(" ");
    if (!autoRender) return NextResponse.json({ ok: true, message: "Script researched and checked. Review your scenes below.", draft,
      ...(combinedNote ? { note: combinedNote } : {}) });
    stage = "queue";
    try {
      const saved = await safeInsertVideo(client, draft, userId, requestId);
      if (storyId) await markBriefingQueued(client, storyId);
      const dispatch = await dispatchStudioWorker();
      return NextResponse.json({ ok: true, draft, video: normalizeVideo(saved), message: "Video queued automatically.",
        note: [dispatch.note, combinedNote].filter(Boolean).join(" ") });
    } catch (error) {
      console.error("Studio could not queue generated draft", error);
      if (storyId) throw error;
      return NextResponse.json({ ok: true, draft, message: "Script generated. The render could not be queued.", note: toSafeMessage(error) });
    }
  } catch (error) {
    const step = error && typeof error === "object" && "step" in error && typeof (error as { step?: unknown }).step === "string"
      ? `${stage}:${(error as { step: string }).step}`
      : stage;
    console.error("Studio script generation failed", { stage: step, error });
    return NextResponse.json(errorResponse(error, step), { status: statusFor(error) });
  }
}
