import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { normalizeDraft, toSafeMessage, type Draft, type VideoRevision } from "./studio.ts";
import { MAX_VIDEO_SCENES, MAX_VIDEO_SECONDS, MAX_VIDEO_MINUTES, MIN_AI_CINEMA_SECONDS, MIN_VIDEO_SECONDS, STUDIO_STORAGE_BUDGET_BYTES, validAiCinemaDuration } from "./studio-limits.ts";
import { addViewerPrompt } from "./studio-growth.ts";
import { ensureFullCinemaBeats } from "./studio-ai-director.ts";
import { dispatchWorkflow, safeDispatchRepositoryEvent } from "./studio-dispatch.ts";
import { normalizeCustomFillMode, toLegacyFootageFillMode, unassignedStrictManualScenes } from "./studio-custom-match.ts";
import { runtimeEnv, sanitizeUpstreamError } from "./studio-env.ts";

export class StudioAuthError extends Error { constructor(message = "Please sign in to use Studio.") { super(message); } }
const url = () => runtimeEnv("NEXT_PUBLIC_SUPABASE_URL") || runtimeEnv("SUPABASE_URL");
const anon = () => runtimeEnv("NEXT_PUBLIC_SUPABASE_ANON_KEY");
const role = () => runtimeEnv("SUPABASE_SERVICE_ROLE_KEY") || runtimeEnv("SUPABASE_SECRET_KEY");
export class StudioRequestError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}

export async function studioContext(request: Request): Promise<{ client: SupabaseClient; userId: string; userEmail: string }> {
  const auth = request.headers.get("authorization") || "";
  const jwt = /^Bearer (.+)$/i.exec(auth)?.[1];
  if (!jwt) throw new StudioAuthError();
  if (!url() || !anon()) throw new Error("Studio Supabase URL or anon key is missing.");
  const userClient = createClient(url(), anon(), { auth: { autoRefreshToken: false, persistSession: false },
    global: { headers: { Authorization: "Bearer " + jwt } } });
  const { data, error } = await userClient.auth.getUser(jwt);
  if (error || !data.user) throw new StudioAuthError("Your session has expired. Please sign in again.");
  if (!role()) throw new Error("Studio storage credentials are missing.");
  // A service-role key bypasses RLS: never grant it to arbitrary authenticated users.
  const allowed = (runtimeEnv("STUDIO_ALLOWED_EMAILS") || runtimeEnv("STUDIO_OWNER_EMAIL"))
    .split(/[,;]/).map(email => email.trim().toLowerCase()).filter(Boolean);
  if (!allowed.length) throw new Error("Set STUDIO_ALLOWED_EMAILS to the studio owner's sign-in email before enabling service-role access.");
  if (!data.user.email || !allowed.includes(data.user.email.toLowerCase())) {
    throw new StudioAuthError("Your account is not authorized for this Studio.");
  }
  return {
    client: createClient(url(), role(), { auth: { autoRefreshToken: false, persistSession: false } }),
    userId: data.user.id,
    userEmail: data.user.email.toLowerCase(),
  };
}
export async function studioClient(request: Request) {
  return (await studioContext(request)).client;
}

/** Service-role client for trusted server-to-server routes (e.g. Jarvis push relay). Callers must authenticate first. */
export function serviceRoleClient(): SupabaseClient {
  if (!url() || !role()) throw new Error("Studio Supabase URL or service-role key is missing.");
  return createClient(url(), role(), { auth: { autoRefreshToken: false, persistSession: false } });
}

export function statusFor(error: unknown) {
  if (error instanceof StudioAuthError) return 401;
  if (error instanceof StudioRequestError) return error.status;
  const value = error as { code?: string; status?: number; step?: string } | null;
  if (typeof value?.step === "string" && Number.isInteger(value?.status) && Number(value?.status) >= 400 && Number(value?.status) <= 599) {
    return Number(value.status);
  }
  return ["MODAL_LEDGER_MIGRATION_REQUIRED", "MODAL_BUDGET_CONFIGURATION_MISSING"].includes(value?.code || "") &&
    Number.isInteger(value?.status) && Number(value?.status) >= 400 && Number(value?.status) <= 599 ? Number(value?.status) : 500;
}

export async function requestObject(request: Request): Promise<Record<string, unknown>> {
  const value = await request.json().catch(() => null);
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new StudioRequestError("Send a valid JSON object.", 400);
  return value as Record<string, unknown>;
}

export const jobIdOf = (value: unknown) => typeof value === "string" &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value) ? value : undefined;

export async function findVideo(client: SupabaseClient, id: string) {
  const { data, error } = await client.from("videos").select("*").eq("id", id).maybeSingle();
  if (error) throw error;
  return data;
}

export function errorResponse(error: unknown, stage?: string) {
  const message = sanitizeUpstreamError(toSafeMessage(error, "The request failed."), 400) || "The request failed.";
  return { ok: false, ...(stage ? { stage } : {}), error: message };
}
const missingColumn = (error: unknown) => {
  const x = error as { code?: string } | null;
  return x?.code === "PGRST204" || /column .* does not exist|could not find the .* column|schema cache/i.test(toSafeMessage(error, ""));
};
export function scriptPayload(draft: Draft) {
  return { ...draft, aspect_ratio: draft.format, duration: draft.duration_seconds, metadata: {
    aspect_ratio: draft.format, duration: draft.duration_seconds, description: draft.description,
    tags: draft.tags, sources: draft.sources, community_post: draft.community_post,
    thumbnail_mode: draft.thumbnail_mode === "video_frame" ? "video_frame" : "brand",
    thumbnail_asset_key: draft.thumbnail_asset_key || null, custom_creation: draft.custom_creation === true,
    ...(draft.jarvis_ticket_id ? { jarvis_ticket_id: draft.jarvis_ticket_id } : {}),
    ...(draft.ai_cinema_mode === true ? { ai_cinema_mode: true, ai_video_tier: draft.ai_video_tier || "eco_480p",
      ai_strategy: draft.ai_strategy || "full_cinema", ai_style_bible: draft.ai_style_bible || "",
      ai_fallback_on_cap: draft.ai_fallback_on_cap !== false, ai_include_presenter: draft.ai_include_presenter === true,
      ai_lipsync_enabled: draft.ai_lipsync_enabled === true,
      ...(draft.verbatim_script === true ? { verbatim_script: true } : {}) } : {}),
    avatar_mode: draft.avatar_mode || "off", avatar_asset_key: draft.avatar_asset_key || null, audio_track_key: draft.audio_track_key || null,
    podcast_source_key: draft.podcast_source_key || null, podcast_mode: draft.podcast_mode === true,
    podcast_cutaway_mode: draft.podcast_cutaway_mode || "verified_and_pixabay", podcast_display_mode: draft.podcast_display_mode || "showcase_panel",
    podcast_script_mode: draft.podcast_script_mode || (draft.podcast_source_key ? "uploaded_audio" : "dual_kokoro"),
    lipsync_enabled: draft.podcast_mode === true ? draft.lipsync_enabled !== false : draft.lipsync_enabled === true,
    host_a_voice: draft.host_a_voice || "bm_george", host_b_voice: draft.host_b_voice || "bf_emma",
    ...(draft.podcast_turns?.length ? { podcast_turns: draft.podcast_turns } : {}),
    podcast_host_a_asset_key: draft.podcast_host_a_asset_key || null,
    podcast_host_b_asset_key: draft.podcast_host_b_asset_key || null, youtube_library: draft.youtube_library === true,
    host_a_name: draft.host_a_name || "Host A", host_b_name: draft.host_b_name || "Host B", speaker_count: draft.speaker_count || 2,
    speaker_layout: draft.speaker_layout || "dynamic_studio", studio_wide_asset_key: draft.studio_wide_asset_key || null,
    host_a_talk_asset_key: draft.host_a_talk_asset_key || null, host_b_talk_asset_key: draft.host_b_talk_asset_key || null,
    studio_theme: draft.studio_theme || "warm_studio", cutaway_r2_keys: draft.cutaway_r2_keys || [], auto_cutaways: draft.auto_cutaways !== false,
    show_waveform: draft.show_waveform === true, show_captions: draft.show_captions !== false && draft.podcast_mode === true ? true : draft.show_captions === true, show_title_card: draft.show_title_card === true,
    studio_grade: draft.studio_grade !== false, listener_reactions: draft.listener_reactions !== false, audio_mastering: draft.audio_mastering !== false,
    template_id: draft.template_id || null, template: draft.template || null, clip_audio_mode: draft.clip_audio_mode || "hybrid",
    custom_fill_mode: normalizeCustomFillMode(draft.custom_fill_mode, draft.footage_fill_mode || draft.template?.footage_fill_mode),
    footage_fill_mode: draft.footage_fill_mode || toLegacyFootageFillMode(normalizeCustomFillMode(draft.custom_fill_mode, draft.template?.footage_fill_mode)),
    music_volume: draft.template?.music_volume ?? 0.18, music_ducking: draft.template?.music_ducking ?? 12,
    video_url: "", youtube_url: "", error_message: "" } };
}
export async function checkPreviewCapacity(client: SupabaseClient) {
  let used = 0;
  const names = [process.env.SUPABASE_VIDEO_BUCKET || "renders", process.env.SUPABASE_THUMBNAIL_BUCKET || "thumbnails", "studio-masters"];
  for (const name of names) {
    for (let offset = 0; ; offset += 200) {
      const { data, error } = await client.storage.from(name).list("", { limit: 200, offset });
      if (error) {
        if (name === "studio-masters" && offset === 0 && (String(error.statusCode) === "404" || /bucket not found/i.test(error.message))) break;
        throw new StudioRequestError("Could not verify Studio's available storage. Try again shortly.", 503);
      }
      used += (data || []).reduce((sum, item) => sum + (Number(item.metadata?.size) || 0), 0);
      if (!data || data.length < 200) break;
    }
  }
  if (used >= STUDIO_STORAGE_BUDGET_BYTES) throw new StudioRequestError("Studio media storage is nearly full. Publish or remove unused Studio productions before queueing another.", 507);
}
export async function safeInsertVideo(client: SupabaseClient, approved: unknown, userId?: string, jobId?: string, revision?: VideoRevision) {
  if (jobId && await archivedUpload(client, jobId)) throw new StudioRequestError("This production is already uploaded to YouTube and its Studio files were cleaned up.", 409);
  const normalized = normalizeDraft(approved);
  const skipViewerPrompt = Boolean(revision) || normalized.verbatim_script === true || (normalized.ai_cinema_mode === true && normalized.duration_seconds < MIN_VIDEO_SECONDS);
  const withPrompt = skipViewerPrompt ? normalized : addViewerPrompt(normalized);
  const draft = ensureFullCinemaBeats(withPrompt);
  if (!draft.title.trim() || draft.scenes.length < 1 || draft.scenes.some(scene => !scene.narration.trim())) {
    throw new StudioRequestError("A title and narration for every scene are required.", 400);
  }
  if (draft.podcast_mode === true && !draft.description.trim()) {
    throw new StudioRequestError("A Podcast description is required before rendering.", 400);
  }
  if (draft.ai_cinema_mode === true && draft.custom_creation !== true && draft.podcast_mode !== true &&
      !validAiCinemaDuration(draft.duration_seconds)) {
    throw new StudioRequestError("AI Cinema supports durations from 15 seconds to 10 minutes.", 400);
  }
  const customFillMode = normalizeCustomFillMode(draft.custom_fill_mode, draft.footage_fill_mode || draft.template?.footage_fill_mode);
  if (draft.custom_creation === true && draft.podcast_mode !== true && customFillMode === "strict_manual") {
    const missingScenes = unassignedStrictManualScenes(draft.scenes);
    if (missingScenes.length) {
      throw new StudioRequestError(`Strict manual mode requires an assigned asset for every scene. Assign assets to scene(s): ${missingScenes.join(", ")}.`, 400);
    }
  }
  if (draft.scenes.length > MAX_VIDEO_SCENES) throw new StudioRequestError(`Maximum ${MAX_VIDEO_SCENES} scenes per video.`, 400);
  const minDurationSeconds = draft.ai_cinema_mode === true ? MIN_AI_CINEMA_SECONDS : MIN_VIDEO_SECONDS;
  if (!Number.isFinite(draft.duration_seconds) || draft.duration_seconds < minDurationSeconds ||
      (draft.podcast_mode !== true && draft.duration_seconds > MAX_VIDEO_SECONDS)) {
    throw new StudioRequestError(
      draft.ai_cinema_mode === true
        ? "AI Cinema supports durations from 15 seconds to 10 minutes."
        : `Set a target duration between 1 and ${MAX_VIDEO_MINUTES} minutes.`,
      400,
    );
  }
  await checkPreviewCapacity(client);
  const packed = scriptPayload(draft);
  const metadata = { ...packed.metadata, custom_creation: draft.custom_creation === true, podcast_mode: draft.podcast_mode === true,
    thumbnail_mode: draft.thumbnail_mode === "video_frame" ? "video_frame" : "brand",
    ...(draft.ai_cinema_mode === true ? { ai_cinema_mode: true, ai_video_tier: draft.ai_video_tier || "eco_480p",
      ai_strategy: draft.ai_strategy || "full_cinema", ai_style_bible: draft.ai_style_bible || "",
      ai_fallback_on_cap: draft.ai_fallback_on_cap !== false, ai_include_presenter: draft.ai_include_presenter === true,
      ai_lipsync_enabled: draft.ai_lipsync_enabled === true,
      ...(draft.verbatim_script === true ? { verbatim_script: true } : {}) } : {}),
    podcast_cutaway_mode: draft.podcast_cutaway_mode || "verified_and_pixabay", podcast_display_mode: draft.podcast_display_mode || "showcase_panel",
    podcast_script_mode: draft.podcast_script_mode || (draft.podcast_source_key ? "uploaded_audio" : "dual_kokoro"),
    lipsync_enabled: draft.podcast_mode === true ? draft.lipsync_enabled !== false : draft.lipsync_enabled === true,
    host_a_voice: draft.host_a_voice || "bm_george", host_b_voice: draft.host_b_voice || "bf_emma",
    ...(draft.podcast_turns?.length ? { podcast_turns: draft.podcast_turns } : {}),
    podcast_host_a_asset_key: draft.podcast_host_a_asset_key || null,
    podcast_host_b_asset_key: draft.podcast_host_b_asset_key || null, youtube_library: draft.youtube_library === true,
    host_a_name: draft.host_a_name || "Host A", host_b_name: draft.host_b_name || "Host B", speaker_count: draft.speaker_count || 2,
    speaker_layout: draft.speaker_layout || "dynamic_studio", studio_wide_asset_key: draft.studio_wide_asset_key || null,
    host_a_talk_asset_key: draft.host_a_talk_asset_key || null, host_b_talk_asset_key: draft.host_b_talk_asset_key || null,
    studio_theme: draft.studio_theme || "warm_studio", cutaway_r2_keys: draft.cutaway_r2_keys || [], auto_cutaways: draft.auto_cutaways !== false,
    show_waveform: draft.show_waveform === true, show_captions: draft.show_captions !== false && draft.podcast_mode === true ? true : draft.show_captions === true, show_title_card: draft.show_title_card === true,
    studio_grade: draft.studio_grade !== false, listener_reactions: draft.listener_reactions !== false, audio_mastering: draft.audio_mastering !== false,
    avatar_mode: draft.avatar_mode || "off", avatar_asset_key: draft.avatar_asset_key || null,
    audio_track_key: draft.audio_track_key || null, podcast_source_key: draft.podcast_source_key || null,
    template_id: draft.template_id || null, template: draft.template || null, clip_audio_mode: draft.clip_audio_mode || "hybrid",
    custom_fill_mode: customFillMode,
    footage_fill_mode: draft.footage_fill_mode || toLegacyFootageFillMode(customFillMode),
    music_volume: draft.template?.music_volume ?? 0.18, music_ducking: draft.template?.music_ducking ?? 12, ...(revision ? { revision } : {}) };
  // Actual production table uses scenes JSON and may have no metadata/script columns.
  // Keep custom thumbnail, duration and YouTube metadata alongside the first scene.
  const enrichedScenes = draft.scenes.map((scene, index) => index === 0
    ? { ...scene, _studio: { ...metadata, duration_seconds: draft.duration_seconds, thumbnail_title: draft.thumbnail_title || draft.title, format: draft.format, tags: draft.tags } }
    : scene);
  const withUser = (payload: Record<string, unknown>) => ({ ...payload, ...(userId ? { user_id: userId } : {}), ...(jobId ? { id: jobId } : {}) });
  const candidates: Record<string, unknown>[] = [
    withUser({ title: draft.title, status: "pending", description: draft.description, tags: draft.tags,
      format: draft.format, duration_seconds: draft.duration_seconds, thumbnail_title: draft.thumbnail_title || draft.title, scenes: enrichedScenes }),
    withUser({ title: draft.title, status: "pending", description: draft.description, scenes: enrichedScenes }),
    withUser({ title: draft.title, status: "pending", scenes: enrichedScenes }),
    withUser({ title: draft.title, status: "pending", scenes: JSON.stringify(enrichedScenes) }),
    withUser({ title: draft.title, status: "pending", script: { ...packed, metadata, ...(revision ? { revision } : {}) } }),
    withUser({ title: draft.title, status: "pending", scenes: { ...packed, ...metadata } }),
  ];
  let lastError: unknown;
  for (const payload of candidates) {
    const { data, error } = await client.from("videos").insert(payload).select("*").single();
    if (!error && data) return data;
    if (error?.code === "23505" && jobId) {
      const existing = await client.from("videos").select("*").eq("id", jobId).single();
      if (existing.data) return existing.data;
    }
    lastError = error;
    if (!missingColumn(error) && !/invalid input syntax|json|expected array|type mismatch|null value|check constraint|violates not-null/i.test(toSafeMessage(error))) break;
  }
  throw new Error("Could not save approved video: " + toSafeMessage(lastError, "Check the videos table schema and RLS policies."));
}
export async function archivedUpload(client: SupabaseClient, id: string) {
  const { data, error } = await client.from("studio_upload_history").select("id,youtube_id").eq("id", id).maybeSingle();
  if (error) throw error;
  return data;
}
export async function recentTitles(client: SupabaseClient) {
  const results = await Promise.all(["videos", "studio_upload_history"].map(table =>
    client.from(table).select("title,created_at").order("created_at", { ascending: false }).limit(35)));
  for (const result of results) if (result.error) throw result.error;
  const rows = results.flatMap(result => result.data || []).sort((a,b) => String(b.created_at).localeCompare(String(a.created_at)));
  return [...new Set(rows.map(row => String(row.title || "").slice(0, 150)).filter(Boolean))].slice(0, 35);
}
export const STUDIO_DAILY_LIMIT = Math.max(1, Math.min(20, Number(process.env.STUDIO_DAILY_LIMIT || 6) || 6));
export function lagosStartOfDay(): string {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "Africa/Lagos", day: "2-digit", month: "2-digit", year: "numeric" }).formatToParts(new Date());
  const get = (kind: string) => parts.find(p => p.type === kind)?.value || "";
  return new Date(get("year") + "-" + get("month") + "-" + get("day") + "T00:00:00+01:00").toISOString();
}
export async function quotaOf(client: SupabaseClient) {
  const results = await Promise.all(["videos", "studio_upload_history"].map(table => client.from(table).select("id").gte("created_at", lagosStartOfDay())));
  for (const result of results) if (result.error) throw result.error;
  const used = new Set(results.flatMap(result => (result.data || []).map(row => row.id))).size;
  return { used, limit: STUDIO_DAILY_LIMIT, timezone: "Africa/Lagos" };
}

export function studioDispatchAvailable() {
  return Boolean(workflowDispatchToken());
}

/**
 * Token for workflow_dispatch (needs Actions: Read and write). GH_DISPATCH_TOKEN is deliberately
 * excluded: a fine-grained Contents-only token can fire repository_dispatch but gets 403 here,
 * which previously left jobs stuck in Queued with only a server-side log line.
 */
function workflowDispatchToken() {
  return (runtimeEnv("STUDIO_GITHUB_DISPATCH_TOKEN") || runtimeEnv("GITHUB_TOKEN") || runtimeEnv("GH_PAT") || runtimeEnv("GH_TOKEN")).trim();
}

/** Token for repository_dispatch wakeups (render_completed / render_failed / quota_warning / jarvis_wakeup). */
function repositoryDispatchToken() {
  return (runtimeEnv("GH_DISPATCH_TOKEN") || runtimeEnv("STUDIO_GITHUB_DISPATCH_TOKEN") || runtimeEnv("GITHUB_TOKEN") || runtimeEnv("GH_PAT") || runtimeEnv("GH_TOKEN")).trim();
}

/** Phase 2B: fire-and-forget `quota_warning` repository_dispatch when the daily Studio allowance is full. Never throws. */
export async function notifyQuotaWarning(used: number, limit: number): Promise<void> {
  const token = repositoryDispatchToken();
  if (!token) {
    console.log(JSON.stringify({ event: "quota-warning-skipped", reason: "GH_DISPATCH_TOKEN not configured" }));
    return;
  }
  await safeDispatchRepositoryEvent(token, "quota_warning", {
    used, limit, triggered_at: new Date().toISOString(),
  });
}

export async function dispatchStudioAction(
  workflow: "studio_worker.yml" | "nightly_research.yml" | "studio_maintenance.yml",
  inputs?: Record<string, string>,
) {
  const token = workflowDispatchToken();
  if (!token) return false;
  try {
    await dispatchWorkflow(token, workflow, inputs);
    return true;
  } catch (error) {
    console.warn("[studio dispatch]", workflow, error instanceof Error ? error.message : "Unknown error");
    return false;
  }
}

export async function dispatchStudioWorker(thumbnailVideoId?: string) {
  const dispatched = await dispatchStudioAction("studio_worker.yml", thumbnailVideoId ? { thumbnail_video_id: thumbnailVideoId } : undefined);
  if (dispatched) return { dispatched, note: "Worker dispatched." };
  if (!workflowDispatchToken()) {
    return { dispatched, note: "Render worker dispatch is not configured: set STUDIO_GITHUB_DISPATCH_TOKEN (Actions read/write) on the Worker. This job stays queued until then." };
  }
  return { dispatched, note: "Automatic rendering is queued. Scheduled processing will take over if immediate dispatch is unavailable." };
}
