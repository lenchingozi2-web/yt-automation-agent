import { NextResponse } from "next/server";
import { normalizeDraft, normalizeVideo, toSafeMessage } from "@/src/lib/studio";
import { researchedDraft } from "@/src/lib/studio-research";
import { MAX_VIDEO_SECONDS, validVideoDuration } from "@/src/lib/studio-limits";
import { getResearchIdea, markBriefingQueued, queueBriefingResearch } from "@/src/lib/studio-briefing";
import { archivedUpload, dispatchStudioWorker, errorResponse, findVideo, jobIdOf, quotaOf, recentTitles, requestObject, safeInsertVideo, statusFor, studioContext, StudioRequestError } from "@/src/lib/studio-server";

export const maxDuration = 300;
export const dynamic = "force-dynamic";

export async function POST(request: Request) {
  try {
    const { client, userId } = await studioContext(request);
    const body = await requestObject(request);
    const autoRender = body.autoRender === true;
    const storyId = jobIdOf(body.researchIdeaId);
    if (body.researchIdeaId !== undefined && !storyId) throw new StudioRequestError("Choose a valid briefing story.", 400);
    const prompt = typeof body.prompt === "string" ? body.prompt.trim() : "";
    if (!storyId && (prompt.length < 3 || prompt.length > 4000)) return NextResponse.json({ ok: false, error: "Enter a topic between 3 and 4000 characters." }, { status: 400 });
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
      if (quota.used >= quota.limit) return NextResponse.json({ ok: false, error: "Daily production allowance reached. You can retry existing failed videos." }, { status: 429 });
    }
    const podcastMode = body.podcast_mode === true;
    if (storyId && !podcastMode && !validVideoDuration(body.duration)) throw new StudioRequestError("Select a video length between 1 and 30 minutes before drafting this story.", 400);
    const seconds = podcastMode ? Math.max(60, Math.round(Number(body.duration) || 60)) : Math.round(Math.max(60, Math.min(MAX_VIDEO_SECONDS, Number(body.duration) || 180)));
    const format = body.format === "9:16" ? "9:16" : "16:9";
    const story = storyId ? await getResearchIdea(client, storyId) : undefined;
    const brief = story ? "Create a video script from this story. Naturally cite its references in the voiceover and append the exact URLs to the YouTube description." : prompt;
    if (story && autoRender) {
      const saved = await queueBriefingResearch(client, userId, story, seconds, format);
      await markBriefingQueued(client, story.id);
      const dispatch = await dispatchStudioWorker();
      return NextResponse.json({ ok: true, video: normalizeVideo(saved),
        message: "Video preparation queued from completed daily research.", note: dispatch.note }, { status: 202 });
    }
    const customCreation = body.custom_creation === true && !podcastMode;
    const draft = { ...await researchedDraft(brief, seconds, format, await recentTitles(client), story, customCreation && body.skip_source_verification === true),
      custom_creation: body.custom_creation === true || body.podcast_mode === true,
      podcast_mode: podcastMode,
      podcast_cutaway_mode: body.podcast_cutaway_mode === "sparse_cutaways" ? "sparse_cutaways" : "hosts_only",
      template: customCreation && body.template && typeof body.template === "object" ? body.template : undefined,
      clip_audio_mode: customCreation && ["keep_native", "replace_tts", "hybrid"].includes(String(body.clip_audio_mode)) ? body.clip_audio_mode : undefined,
      footage_fill_mode: customCreation && ["custom_only", "auto_fill_shortage", "augment_scenes"].includes(String(body.footage_fill_mode)) ? body.footage_fill_mode : undefined };
    if (!autoRender) return NextResponse.json({ ok: true, message: "Script researched and checked. Review your scenes below.", draft });
    try {
      const saved = await safeInsertVideo(client, draft, userId, requestId);
      if (storyId) await markBriefingQueued(client, storyId);
      const dispatch = await dispatchStudioWorker();
      return NextResponse.json({ ok: true, draft, video: normalizeVideo(saved), message: "Video queued automatically.", note: dispatch.note });
    } catch (error) {
      console.error("Studio could not queue generated draft", error);
      if (storyId) throw error;
      return NextResponse.json({ ok: true, draft, message: "Script generated. The render could not be queued.", note: toSafeMessage(error) });
    }
  } catch (error) {
    console.error("Studio script generation failed", error);
    return NextResponse.json(errorResponse(error), { status: statusFor(error) });
  }
}
