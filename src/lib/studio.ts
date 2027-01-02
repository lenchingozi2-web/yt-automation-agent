import { MAX_VIDEO_SECONDS } from "./studio-limits.ts";
import type { ClipAudioMode, CustomVideoTemplate, FootageFillMode } from "./custom-video-templates.ts";
import { normalizeCustomFillMode, toLegacyFootageFillMode, type CustomFillMode, type SceneAssetMatchSource } from "./studio-custom-match.ts";

export type { CustomFillMode, SceneAssetMatchSource };
export type AiBeatSource = "ai_t2v" | "ai_i2v_chain" | "pixabay" | "ken_burns" | "custom";
export type AiVideoTier = "eco_480p" | "balanced" | "hd_720p";
export type AiCinemaStrategy = "hook_only" | "hybrid" | "full_cinema";
export type ThumbnailMode = "brand" | "video_frame";
export type AiBeat = { beat_index: number; source: AiBeatSource; prompt: string; duration_sec: number; talking_closeup?: boolean };
export type Scene = { scene_number: number; narration: string; search_queries: string[]; estimated_duration?: number; source_ids?: number[]; chapter_title?: string; visual_notes?: string; footage_override?: boolean; custom_image?: string; custom_clip?: string; r2_asset_key?: string; asset_manual_pin?: boolean; asset_match_source?: SceneAssetMatchSource; asset_match_score?: number; asset_match_reason?: string; avatar_full?: boolean; pixabay_fallback?: boolean; source_override?: "custom_image" | "custom_clip" | "avatar_full" | "pixabay_fallback"; ai_beats?: AiBeat[] };
export const DEFAULT_USER_HOST_AVATAR_KEY = "avatars/user_host_avatar.jpg";
export const DEFAULT_FEMALE_CO_HOST_AVATAR_KEY = "avatars/female_co_presenter.jpg";
export const DEFAULT_HOST_A_VOICE = "bm_george";
export const DEFAULT_HOST_B_VOICE = "bf_emma";
export const KOKORO_MALE_VOICES = [
  { id: "bm_george", label: "George (UK Male · Posh Documentary)" },
  { id: "bm_daniel", label: "Daniel (UK Male · Posh Broadcast)" },
  { id: "am_michael", label: "Michael (US Male · Warm)" },
  { id: "am_fenrir", label: "Fenrir (US Male · Deep)" },
  { id: "am_puck", label: "Puck (US Male · Energetic)" },
] as const;
export const KOKORO_FEMALE_VOICES = [
  { id: "bf_emma", label: "Emma (UK Female · Posh Studio)" },
  { id: "af_heart", label: "Heart (US Female · Expressive)" },
  { id: "bf_isabella", label: "Isabella (UK Female · Warm)" },
  { id: "af_bella", label: "Bella (US Female · Conversational)" },
  { id: "af_sarah", label: "Sarah (US Female · Crisp)" },
  { id: "af_nicole", label: "Nicole (US Female · Calm)" },
  { id: "af_aoede", label: "Aoede (US Female · Bright)" },
  { id: "af_kore", label: "Kore (US Female · Clear)" },
] as const;
export const KOKORO_VOICE_IDS: readonly string[] = [
  ...KOKORO_MALE_VOICES.map((v) => v.id),
  ...KOKORO_FEMALE_VOICES.map((v) => v.id),
];
export type PodcastCutawayMode = "verified_and_pixabay" | "verified_only" | "hosts_only" | "sparse_cutaways";
export type PodcastDisplayMode = "showcase_panel" | "popup_callout" | "detail_pip";
export type PodcastOverlapMode = "interrupt" | "backchannel" | "overlap" | "pause" | "normal";
export type PodcastTurnInput = { speaker: "host_a" | "host_b"; text: string; asset_cue?: string; display_mode?: PodcastDisplayMode; interrupt?: boolean; overlap_mode?: PodcastOverlapMode; emotion?: string };
export type PodcastStudioSettings = { host_a_name?: string; host_b_name?: string; host_a_voice?: string; host_b_voice?: string; podcast_display_mode?: PodcastDisplayMode; podcast_script_mode?: "dual_kokoro" | "uploaded_audio"; podcast_turns?: PodcastTurnInput[]; lipsync_enabled?: boolean; speaker_count?: 1 | 2; speaker_layout?: "dynamic_studio" | "wide_only" | "solo_host"; studio_wide_asset_key?: string; host_a_talk_asset_key?: string; host_b_talk_asset_key?: string; studio_theme?: "warm_studio" | "obsidian_studio" | "daylight_loft"; cutaway_r2_keys?: string[]; auto_cutaways?: boolean; show_waveform?: boolean; show_captions?: boolean; show_title_card?: boolean; studio_grade?: boolean; listener_reactions?: boolean; audio_mastering?: boolean };
export type Draft = { title: string; description: string; tags: string[]; format: "16:9" | "9:16"; duration_seconds: number; scenes: Scene[]; thumbnail_title?: string; thumbnail_mode?: ThumbnailMode; thumbnail_asset_key?: string; sources?: ResearchSource[]; community_post?: string; custom_creation?: boolean; podcast_mode?: boolean; ai_cinema_mode?: boolean; ai_video_tier?: AiVideoTier; ai_strategy?: AiCinemaStrategy; ai_style_bible?: string; ai_fallback_on_cap?: boolean; ai_include_presenter?: boolean; ai_lipsync_enabled?: boolean; verbatim_script?: boolean; podcast_cutaway_mode?: PodcastCutawayMode; podcast_host_a_asset_key?: string; podcast_host_b_asset_key?: string; youtube_library?: boolean; avatar_mode?: "off" | "pip" | "full-scene"; avatar_asset_key?: string; audio_track_key?: string; podcast_source_key?: string; template_id?: string; template?: CustomVideoTemplate; clip_audio_mode?: ClipAudioMode; footage_fill_mode?: FootageFillMode; custom_fill_mode?: CustomFillMode; jarvis_ticket_id?: string } & PodcastStudioSettings;
export type ResearchSource = { id?: number; title: string; url: string; publisher: string };
export const PUBMED_SOURCE = /^https:\/\/pubmed\.ncbi\.nlm\.nih\.gov\/(\d+)\/$/;
export const ERIC_SOURCE = /^https:\/\/eric\.ed\.gov\/\?id=(E[JD]\d+)$/;
export function isBriefingSource(url: string) {
  return PUBMED_SOURCE.test(url) || ERIC_SOURCE.test(url);
}
export type RevisionMode = "audio" | "visual" | "rewrite";
export type VideoRevision = { parent_id: string; root_id?: string; scene_number: number; mode: RevisionMode; original_media: boolean };
export type StudioVideo = Draft & { id: string; status: string; video_url?: string; youtube_url?: string; youtube_id?: string; thumbnail_url?: string; preview_expired_at?: string; preview_resolution?: number; has_full_quality_master?: boolean; error_message?: string; progress_note?: string; publish_status?: string; promotion_status?: string; publish_error?: string; publish_approved_at?: string; publish_retry_at?: string; publish_at?: string; youtube_chapters?: { start: number; title: string }[]; youtube_visibility_at_upload?: string; thumbnail_publish_status?: string; actual_duration_seconds?: number; render_version?: string; automation?: string; created_at?: string; render_started_at?: string; completed_at?: string; revision?: VideoRevision; scene_times?: { scene_number: number; start: number }[]; fallback_used?: boolean; fallback_reason?: string; fallback_clip_count?: number; ai_cinema_telemetry?: Record<string, unknown>; };
export function youtubeStudioUrl(video: StudioVideo) {
  return /^[A-Za-z0-9_-]{11}$/.test(video.youtube_id ?? "") ? `https://studio.youtube.com/video/${video.youtube_id}/edit` : "";
}

export function youtubePublishAction(video: StudioVideo): "approve" | "retry" | "recheck" | undefined {
  if (video.status !== "completed" || !video.video_url || video.youtube_id || video.youtube_url ||
      ["uploading", "uploaded"].includes(video.publish_status ?? "") ||
      (video.publish_status === "pending" && !!video.publish_approved_at)) return undefined;
  if (video.publish_status === "upload_uncertain") return "recheck";
  if (["retry", "failed", "auth_required", "not_configured"].includes(video.publish_status ?? "")) return "retry";
  if (!video.publish_approved_at) return "approve";
}

export function canRetryYouTubeThumbnail(video: StudioVideo) {
  return video.status === "completed" && video.publish_status === "uploaded" && !!video.publish_approved_at &&
    video.thumbnail_publish_status === "failed" && !!video.thumbnail_url && !!youtubeStudioUrl(video);
}

export function promotionPending(video: StudioVideo) {
  return video.status === "completed" && video.publish_status === "uploaded" && !!video.youtube_id &&
    ["awaiting_decision", "in_progress"].includes(video.promotion_status ?? "");
}

export function promotionAvailable(video: StudioVideo) {
  return promotionPending(video) && !["pending", "retry"].includes(video.thumbnail_publish_status ?? "");
}

export function toSafeMessage(input: unknown, fallback = "Action completed."): string {
  const seen = new WeakSet<object>();
  function read(value: unknown, depth: number): string {
    if (typeof value === "string") { const s = value.trim(); return s && s !== "[object Object]" ? s : ""; }
    if (value instanceof Error) return read(value.message, depth + 1);
    if (value == null || depth > 4) return "";
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    if (typeof value === "object") {
      if (seen.has(value)) return "";
      seen.add(value);
      const obj = value as Record<string, unknown>;
      for (const key of ["message", "details", "hint", "error", "status", "code"]) {
        const m = read(obj[key], depth + 1); if (m) return m;
      }
    }
    return "";
  }
  return read(input, 0) || fallback;
}
function objectOf(value: unknown): Record<string, unknown> {
  if (typeof value === "string") { try { return objectOf(JSON.parse(value) as unknown); } catch { return {}; } }
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}
export function revisionTarget(scene: unknown, direction: string, sceneCount: number) {
  const mentions = [...new Set([...direction.matchAll(/\bscene\s*(?:#|number\s+)?(\d+)\b/gi)].map((match) => Number(match[1])))];
  const selected = scene == null ? mentions[0] : Number(scene);
  return Number.isInteger(selected) && selected >= 1 && selected <= sceneCount &&
    mentions.every((number) => number === selected) ? selected : undefined;
}

export function revisionMode(value: unknown, direction: string): RevisionMode {
  if (value === "audio" || value === "visual" || value === "rewrite") return value;
  const rewrite = /\b(?:rewrit\w*|rephras\w*|fact.?check|correct (?:the )?(?:claim|script|narration)|(?:change|edit|replace|update|fix) (?:the )?(?:words|wording|script|narration|claim|dialogue)|(?:script|narration) (?:says|mentions|is wrong))\b/i;
  if (rewrite.test(direction)) return "rewrite";
  if (/\b(?:footage|visuals?|align\w*|shots?|(?:replace|change) (?:the )?scene|clips?|images?|b-roll)\b/i.test(direction)) return "visual";
  if (/\b(?:voice(?:over)?|audio|silent|sound|crackl?\w*|narration is missing)\b/i.test(direction)) return "audio";
  return "rewrite";
}

export function footageSubject(direction: string): string | undefined {
  const subject = /\b(?:show(?:ing)?|use|feature|depict(?:ing)?|cut to|replace\s+(?:the\s+)?(?:footage|visuals?|shots?|clips?|(?:scene\s+\d+))\s+with)\s+([^.!?\n]+)/i.exec(direction)?.[1]
    ?.replace(/^\s*(?:an?|the)\s+/i, "")
    .replace(/\b(?:instead|to (?:match|align)|that (?:matches|aligns))\b.*$/i, "").trim();
  return subject && !/^(?:more |better |different )?(?:relevant|aligned|matching|appropriate|different|better|new|related)(?:\s+(?:footage|visuals?|clips?))?$/i.test(subject)
    ? subject.split(/\s+/).slice(0, 6).join(" ").toLowerCase() : undefined;
}

export function footageSearches(scene: Scene, direction: string): string[] {
  const subject = footageSubject(direction);
  const visualSubjects = [
    [/\b(?:blood\s?spot|heel prick|blood sample|blood test)\b/i, "blood sample laboratory"],
    [/\b(?:newborn|infant|baby)\b/i, "newborn hospital"],
    [/\b(?:genetic|dna|methylation)\b/i, "laboratory pipette"],
    [/\b(?:counsel\w*|parents|family|families)\b/i, "doctor consultation"],
    [/\b(?:microscop\w*|specimen)\b/i, "laboratory microscope"],
  ] as const;
  const relevant = visualSubjects.flatMap(([pattern, query]) => pattern.test(scene.narration) ? [query] : []);
  const terms = [
    subject,
    ...relevant.slice(0, 2),
    ...scene.search_queries,
  ].filter((term): term is string => !!term && !/^(?:more |better |different )?(?:relevant|aligned|matching|appropriate|different|better|new|related)(?:\s+(?:footage|visuals?|clips?))?$/i.test(term));
  return [...new Set(terms.map((term) => term.trim().toLowerCase()))].slice(0, 5);
}

function shortLine(value: unknown, limit: number) {
  return typeof value === "string" ? value.replace(/https?:\/\/\S+/gi, "").replace(/[<>]/g, "").replace(/\s+/g, " ").trim().slice(0, limit) || undefined : undefined;
}

const stringOf = (v: unknown, fallback = "") => typeof v === "string" ? v : fallback;
const safeAssetKey = (value: unknown, folder: string) => typeof value === "string" &&
  new RegExp(`^${folder}/[A-Za-z0-9._/-]{1,240}$`).test(value) && !value.includes("//") && !value.split("/").includes("..");
function normalizeAiBeats(value: unknown): AiBeat[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const sources: AiBeatSource[] = ["ai_t2v", "ai_i2v_chain", "pixabay", "ken_burns", "custom"];
  const beats = value.slice(0, 120).flatMap((entry): AiBeat[] => {
    const beat = objectOf(entry);
    if (!Number.isSafeInteger(beat.beat_index) || Number(beat.beat_index) < 0 ||
        !sources.includes(beat.source as AiBeatSource) || typeof beat.prompt !== "string" ||
        !Number.isFinite(beat.duration_sec) || Number(beat.duration_sec) <= 0 || Number(beat.duration_sec) > 30) return [];
    return [{ beat_index: Number(beat.beat_index), source: beat.source as AiBeatSource,
      prompt: beat.prompt.slice(0, 2400), duration_sec: Number(beat.duration_sec),
      ...(beat.talking_closeup === true ? { talking_closeup: true } : {}) }];
  });
  return beats.length ? beats : undefined;
}
export function normalizeDraft(value: unknown): Draft {
  const outer = objectOf(value);
  const packed = objectOf(outer.script);
  const metadata = objectOf(outer.metadata);
  let rawScenes = outer.scenes;
  if (typeof rawScenes === "string") { try { rawScenes = JSON.parse(rawScenes) as unknown; } catch { rawScenes = undefined; } }
  const firstRaw = Array.isArray(rawScenes) ? objectOf(rawScenes[0]) : {};
  const savedSettings = objectOf(firstRaw._studio);
  const source = { ...savedSettings, ...metadata, ...packed, ...Object.fromEntries(Object.entries(outer).filter(([,v]) => v != null && v !== "")) };
  const nested = objectOf(rawScenes || source.scenes);
  const entries = Array.isArray(rawScenes) ? rawScenes : Array.isArray(source.scenes) ? source.scenes : Array.isArray(nested.scenes) ? nested.scenes : Array.isArray(outer.script) ? outer.script : [];
  const matchSources = new Set<SceneAssetMatchSource>(["manual", "semantic_llm", "semantic_keyword", "custom_cycle", "pixabay_fallback"]);
  const scenes: Scene[] = entries.map((raw: unknown, index: number) => {
    const r = objectOf(raw);
    const customImage = safeAssetKey(r.custom_image, "custom-clips") ? r.custom_image as string : undefined;
    const customClip = safeAssetKey(r.custom_clip, "custom-clips") ? r.custom_clip as string : undefined;
    const r2Key = safeAssetKey(r.r2_asset_key, "custom-clips") ? r.r2_asset_key as string : (customClip || customImage);
    const isImgKey = !!r2Key && /\.(?:png|jpe?g|webp|gif)$/i.test(r2Key);
    const resolvedImage = customImage || (r2Key && isImgKey ? r2Key : undefined);
    const resolvedClip = customClip || (r2Key && !isImgKey ? r2Key : undefined);
    const matchSource = matchSources.has(r.asset_match_source as SceneAssetMatchSource) ? r.asset_match_source as SceneAssetMatchSource : undefined;
    const score = Number(r.asset_match_score);
    return { scene_number: index + 1, narration: stringOf(r.narration || r.voiceover || r.text).trim(),
      search_queries: (Array.isArray(r.search_queries) ? r.search_queries : stringOf(r.search_queries || r.keywords).split(",")).filter((q: unknown): q is string => typeof q === "string" && !!q.trim()).map(q => q.trim()).slice(0, 5),
      estimated_duration: Number(r.estimated_duration) || 15, chapter_title: shortLine(r.chapter_title, 80), visual_notes: typeof r.visual_notes === "string" ? r.visual_notes.slice(0, 4000) : undefined,
      source_ids: Array.isArray(r.source_ids) ? [...new Set(r.source_ids.filter((id: unknown): id is number => Number.isSafeInteger(id) && Number(id) > 0))].slice(0, 12) : [],
      ...(r.footage_override === true ? { footage_override: true } : {}),
      ...(resolvedImage ? { custom_image: resolvedImage } : {}),
      ...(resolvedClip ? { custom_clip: resolvedClip } : {}),
      ...(r2Key ? { r2_asset_key: r2Key } : {}),
      ...(r.asset_manual_pin === true ? { asset_manual_pin: true } : r.asset_manual_pin === false ? { asset_manual_pin: false } : {}),
      ...(matchSource ? { asset_match_source: matchSource } : {}),
      ...(Number.isFinite(score) ? { asset_match_score: score } : {}),
      ...(shortLine(r.asset_match_reason, 160) ? { asset_match_reason: shortLine(r.asset_match_reason, 160) } : {}),
      ...(r.avatar_full === true ? { avatar_full: true } : {}),
      ...(r.pixabay_fallback === true ? { pixabay_fallback: true } : {}),
      ...(["custom_image", "custom_clip", "avatar_full", "pixabay_fallback"].includes(String(r.source_override)) ? { source_override: r.source_override as Scene["source_override"] } : {}),
      ...(normalizeAiBeats(r.ai_beats) ? { ai_beats: normalizeAiBeats(r.ai_beats) } : {}) };
  });
  const first = entries.length > 0 ? objectOf(entries[0]) : {};
  const ratio = [savedSettings.format, savedSettings.aspect_ratio, source.format, source.aspect_ratio,
    source.aspectRatio, nested.format, nested.aspect_ratio, first.format].find((candidate) => candidate === "9:16" || candidate === "16:9");
  const minutes = Number(source.durationMinutes);
  const duration = [savedSettings.duration_seconds, savedSettings.duration, source.duration_seconds,
    source.duration, nested.duration_seconds, nested.duration, minutes * 60].map(Number).find((candidate) => Number.isFinite(candidate) && candidate > 0);
  const sources = (Array.isArray(source.sources) ? source.sources : []).flatMap((item) => {
    const raw = objectOf(item);
    const url = stringOf(raw.url);
    const title = stringOf(raw.title).slice(0, 240);
    if (!title || !(isBriefingSource(url) || /^https:\/\/(?:pubmed\.ncbi\.nlm\.nih\.gov\/\d+|en\.wikipedia\.org\/\?curid=\d+)$/.test(url))) return [];
    return [{ id: Number.isSafeInteger(raw.id) ? Number(raw.id) : undefined, url, title, publisher: stringOf(raw.publisher).slice(0, 120) }];
  }).slice(0, 120);
  const studioTheme = source.studio_theme === "obsidian_studio" || source.studio_theme === "daylight_loft" ? source.studio_theme : "warm_studio";
  const speakerLayout = source.speaker_layout === "wide_only" || source.speaker_layout === "solo_host" ? source.speaker_layout : "dynamic_studio";
  return { title: stringOf(source.title, "Untitled production"), description: stringOf(source.description || nested.description),
    tags: (Array.isArray(source.tags) ? source.tags : Array.isArray(nested.tags) ? nested.tags : stringOf(source.tags).split(",")).filter((t: unknown): t is string => typeof t === "string" && !!t.trim()),
    format: ratio === "9:16" ? "9:16" : "16:9",
    duration_seconds: Math.round(duration ?? 180), scenes, sources, community_post: shortLine(source.community_post, 350),
    thumbnail_title: stringOf(source.thumbnail_title || nested.thumbnail_title || source.thumbnailTitle || source.title, "New story"),
    thumbnail_mode: source.thumbnail_mode === "video_frame" ? "video_frame" : "brand",
    thumbnail_asset_key: (safeAssetKey(source.thumbnail_asset_key, "custom-clips") || safeAssetKey(source.thumbnail_asset_key, "podcast-assets")) ? source.thumbnail_asset_key as string : undefined,
    jarvis_ticket_id: typeof source.jarvis_ticket_id === "string" && /^jrv-[A-Za-z0-9:_-]{4,80}$/.test(source.jarvis_ticket_id.trim()) ? source.jarvis_ticket_id.trim() : undefined,
    custom_creation: source.custom_creation === true,
    ai_cinema_mode: source.ai_cinema_mode === true,
    ai_video_tier: source.ai_video_tier === "hd_720p" || source.ai_video_tier === "cinema"
      ? "hd_720p"
      : source.ai_video_tier === "balanced"
        ? "balanced"
        : "eco_480p",
    ai_strategy: source.ai_strategy === "hook_only" || source.ai_strategy === "hybrid" || source.ai_strategy === "full_cinema"
      ? source.ai_strategy
      : (source.ai_cinema_mode === true ? "full_cinema" : "hybrid"),
    ai_style_bible: stringOf(source.ai_style_bible).slice(0, 6000),
    ai_fallback_on_cap: source.ai_fallback_on_cap !== false,
    ai_include_presenter: source.ai_include_presenter === true,
    ai_lipsync_enabled: source.ai_lipsync_enabled === true,
    ...(source.verbatim_script === true ? { verbatim_script: true } : {}),
    avatar_mode: source.avatar_mode === "pip" || source.avatar_mode === "full-scene" ? source.avatar_mode : "off",
    avatar_asset_key: safeAssetKey(source.avatar_asset_key, "avatars") ? source.avatar_asset_key as string : undefined,
    audio_track_key: safeAssetKey(source.audio_track_key, "audio-library") ? source.audio_track_key as string : undefined,
    podcast_source_key: safeAssetKey(source.podcast_source_key, "podcasts") ? source.podcast_source_key as string : undefined,
    podcast_mode: source.podcast_mode === true,
    podcast_cutaway_mode: (["verified_and_pixabay", "verified_only", "hosts_only", "sparse_cutaways"] as const).includes(source.podcast_cutaway_mode as PodcastCutawayMode)
      ? (source.podcast_cutaway_mode as PodcastCutawayMode)
      : (source.podcast_mode === true && !source.podcast_source_key ? "verified_and_pixabay" : "hosts_only"),
    podcast_display_mode: (["showcase_panel", "popup_callout", "detail_pip"] as const).includes(source.podcast_display_mode as PodcastDisplayMode)
      ? (source.podcast_display_mode as PodcastDisplayMode)
      : "showcase_panel",
    podcast_script_mode: source.podcast_script_mode === "uploaded_audio" || (source.podcast_script_mode !== "dual_kokoro" && safeAssetKey(source.podcast_source_key, "podcasts"))
      ? "uploaded_audio"
      : "dual_kokoro",
    lipsync_enabled: source.podcast_mode === true ? source.lipsync_enabled !== false : source.lipsync_enabled === true,
    host_a_voice: typeof source.host_a_voice === "string" && KOKORO_VOICE_IDS.includes(source.host_a_voice) ? source.host_a_voice : DEFAULT_HOST_A_VOICE,
    host_b_voice: typeof source.host_b_voice === "string" && KOKORO_VOICE_IDS.includes(source.host_b_voice) ? source.host_b_voice : DEFAULT_HOST_B_VOICE,
    ...(Array.isArray(source.podcast_turns) ? {
      podcast_turns: source.podcast_turns.slice(0, 200).flatMap((entry): PodcastTurnInput[] => {
        const turn = objectOf(entry);
        const txt = stringOf(turn.text || turn.narration).trim();
        if (!txt) return [];
        const speaker = turn.speaker === "host_b" ? "host_b" : "host_a";
        const cue = stringOf(turn.asset_cue || turn.asset_id).trim();
        const dm = (["showcase_panel", "popup_callout", "detail_pip"] as const).includes(turn.display_mode as PodcastDisplayMode)
          ? (turn.display_mode as PodcastDisplayMode) : undefined;
        const om = (["interrupt", "backchannel", "overlap", "pause", "normal"] as const).includes(turn.overlap_mode as PodcastOverlapMode)
          ? (turn.overlap_mode as PodcastOverlapMode) : undefined;
        const emo = typeof turn.emotion === "string" && turn.emotion.trim() ? turn.emotion.trim().slice(0, 32) : undefined;
        const intr = turn.interrupt === true || om === "interrupt" || om === "backchannel" || om === "overlap";
        return [{ speaker, text: txt.slice(0, 2500), ...(cue ? { asset_cue: cue.slice(0, 180) } : {}), ...(dm ? { display_mode: dm } : {}), ...(intr ? { interrupt: true } : {}), ...(om ? { overlap_mode: om } : {}), ...(emo ? { emotion: emo } : {}) }];
      }),
    } : {}),
    podcast_host_a_asset_key: safeAssetKey(source.podcast_host_a_asset_key, "avatars") ? source.podcast_host_a_asset_key as string : (source.podcast_mode === true ? DEFAULT_USER_HOST_AVATAR_KEY : undefined),
    podcast_host_b_asset_key: safeAssetKey(source.podcast_host_b_asset_key, "avatars") ? source.podcast_host_b_asset_key as string : (source.podcast_mode === true ? DEFAULT_FEMALE_CO_HOST_AVATAR_KEY : undefined),
    host_a_name: stringOf(source.host_a_name, "Host A").slice(0, 80), host_b_name: stringOf(source.host_b_name, "Host B").slice(0, 80),
    speaker_count: source.speaker_count === 1 ? 1 : 2, speaker_layout: speakerLayout,
    studio_wide_asset_key: safeAssetKey(source.studio_wide_asset_key, "custom-clips") ? source.studio_wide_asset_key as string : undefined,
    host_a_talk_asset_key: safeAssetKey(source.host_a_talk_asset_key, "custom-clips") ? source.host_a_talk_asset_key as string : undefined,
    host_b_talk_asset_key: safeAssetKey(source.host_b_talk_asset_key, "custom-clips") ? source.host_b_talk_asset_key as string : undefined,
    studio_theme: studioTheme, cutaway_r2_keys: Array.isArray(source.cutaway_r2_keys) ? source.cutaway_r2_keys.filter((key: unknown): key is string => safeAssetKey(key, "custom-clips")).slice(0, 30) : [],
    auto_cutaways: source.auto_cutaways !== false, show_waveform: source.show_waveform === true, show_captions: source.show_captions === true || (source.podcast_mode === true && source.show_captions !== false && !safeAssetKey(source.podcast_source_key, "podcasts")),
    show_title_card: source.show_title_card === true, studio_grade: source.studio_grade !== false, listener_reactions: source.listener_reactions !== false, audio_mastering: source.audio_mastering !== false,
    youtube_library: source.youtube_library === true, template_id: typeof source.template_id === "string" ? source.template_id : undefined,
    template: source.template && typeof source.template === "object" ? source.template as CustomVideoTemplate : undefined,
    clip_audio_mode: source.clip_audio_mode === "keep_native" || source.clip_audio_mode === "replace_tts" ? source.clip_audio_mode : "hybrid",
    custom_fill_mode: normalizeCustomFillMode(source.custom_fill_mode, source.footage_fill_mode || (source.template && typeof source.template === "object" ? (source.template as Record<string, unknown>).footage_fill_mode : undefined)),
    footage_fill_mode: source.footage_fill_mode === "custom_only" || source.footage_fill_mode === "augment_scenes"
      ? source.footage_fill_mode
      : toLegacyFootageFillMode(normalizeCustomFillMode(source.custom_fill_mode, source.footage_fill_mode)) };
}
export function normalizeVideo(raw: unknown): StudioVideo {
  const row = objectOf(raw);
  const draft = normalizeDraft(raw);
  const packed = objectOf(row.script);
  let storedScenes = row.scenes;
  if (typeof storedScenes === "string") { try { storedScenes = JSON.parse(storedScenes) as unknown; } catch { storedScenes = undefined; } }
  const firstScene = Array.isArray(storedScenes) ? objectOf(storedScenes[0]) : {};
  const meta = { ...objectOf(firstScene._studio), ...objectOf(storedScenes), ...objectOf(packed.metadata), ...objectOf(row.metadata), ...packed, ...Object.fromEntries(Object.entries(row).filter(([,v]) => v != null && v !== "")) };
  const youtubeId = stringOf(meta.youtube_id || meta.youtube_video_id);
  const revision = objectOf(meta.revision);
  const revisionDetails: VideoRevision | undefined = typeof revision.parent_id === "string" && Number.isInteger(revision.scene_number) &&
    (revision.mode === "audio" || revision.mode === "visual" || revision.mode === "rewrite") ? {
      parent_id: revision.parent_id, root_id: typeof revision.root_id === "string" ? revision.root_id : undefined, scene_number: Number(revision.scene_number), mode: revision.mode,
      original_media: revision.original_media === true,
    } : undefined;
  const timeline = meta.scene_times || meta.scene_timeline;
  const sceneTimes = Array.isArray(timeline) ? timeline.flatMap((entry) => {
    const { scene_number, start } = objectOf(entry);
    return Number.isInteger(scene_number) && typeof start === "number" && start >= 0 ? [{ scene_number: Number(scene_number), start }] : [];
  }).filter((entry, i, items) => i === 0 || items[i - 1].scene_number !== entry.scene_number) : [];
  const format = meta.actual_format === "9:16" || meta.actual_format === "16:9" ? meta.actual_format : draft.format;
  return { ...draft, format, revision: revisionDetails, scene_times: sceneTimes, id: stringOf(meta.id), status: stringOf(meta.status, "pending").toLowerCase(),
    video_url: meta.preview_expired_at ? "" : stringOf(meta.video_url || meta.storage_url),
    youtube_url: stringOf(meta.youtube_url) || (youtubeId ? "https://www.youtube.com/watch?v=" + encodeURIComponent(youtubeId) : ""),
    youtube_id: youtubeId, created_at: stringOf(meta.created_at),
    render_started_at: stringOf(meta.render_started_at), completed_at: stringOf(meta.completed_at),
    thumbnail_url: meta.thumbnail_expired_at ? "" : stringOf(meta.thumbnail_url), preview_expired_at: stringOf(meta.preview_expired_at),
    error_message: stringOf(meta.error_message || meta.error),
    progress_note: stringOf(meta.progress_note || meta.progress || meta.note),
    publish_status: stringOf(meta.publish_status), promotion_status: stringOf(meta.promotion_status), publish_error: stringOf(meta.publish_error),
    publish_approved_at: stringOf(meta.publish_approved_at), publish_retry_at: stringOf(meta.publish_retry_at),
    publish_at: stringOf(meta.publish_at),
    youtube_chapters: Array.isArray(meta.youtube_chapters) ? meta.youtube_chapters.flatMap((entry) => {
      const { start, title } = objectOf(entry);
      return typeof start === "number" && Number.isFinite(start) && start >= 0 && typeof title === "string" ? [{ start, title }] : [];
    }) : undefined,
    youtube_visibility_at_upload: stringOf(meta.youtube_visibility_at_upload),
    thumbnail_publish_status: stringOf(meta.thumbnail_publish_status),
    actual_duration_seconds: Number(meta.actual_duration_seconds) || undefined,
    preview_resolution: Number(meta.preview_resolution) || undefined,
    has_full_quality_master: Boolean(meta.upload_master && typeof meta.upload_master === "object" &&
      Object.keys(meta.upload_master as object).length),
    render_version: stringOf(meta.render_version), automation: stringOf(meta.automation),
    ...(meta.fallback_used === true ? { fallback_used: true } : {}),
    ...(typeof meta.fallback_reason === "string" && meta.fallback_reason.trim() ? { fallback_reason: meta.fallback_reason.trim() } : {}),
    ...(Number.isFinite(Number(meta.fallback_clip_count)) && Number(meta.fallback_clip_count) > 0 ? { fallback_clip_count: Number(meta.fallback_clip_count) } : {}),
    ...(meta.ai_cinema_telemetry && typeof meta.ai_cinema_telemetry === "object" && !Array.isArray(meta.ai_cinema_telemetry)
      ? { ai_cinema_telemetry: meta.ai_cinema_telemetry as Record<string, unknown> }
      : {}) };
}


export function groupProductions(videos: StudioVideo[]) {
  const byId = new Map(videos.map((video) => [video.id, video]));
  const productions = new Map<string, StudioVideo[]>();
  const timestamp = (video: StudioVideo) => Date.parse(video.created_at ?? "") || 0;
  const newestFirst = [...byId.values()].sort((a, b) => timestamp(b) - timestamp(a));
  for (const video of newestFirst) {
    let source = video;
    const visited = new Set([video.id]);
    while (source.revision && !source.revision.root_id) {
      const parent = byId.get(source.revision.parent_id);
      if (!parent || visited.has(parent.id)) break;
      visited.add(parent.id);
      source = parent;
    }
    const id = source.revision?.root_id || source.revision?.parent_id || source.id;
    const versions = productions.get(id);
    if (versions) versions.push(video);
    else productions.set(id, [video]);
  }
  return [...productions].map(([id, versions]) => ({
    id,
    versions,
    latest: versions[0],
    playable: versions.find((version) => version.status === "completed" && version.video_url),
  }));
}


export function durationFromBrief(brief: string): number | undefined {
  const match = /\b(?:video|script)\s+(?:of|lasting|for)\s+(?:about\s+)?(\d+(?:\.\d+)?)\s*[- ]?\s*(minutes?|mins?|seconds?|secs?)\b|\b(\d+(?:\.\d+)?)\s*[- ]?\s*(minutes?|mins?|seconds?|secs?)\s+(?:long\s+)?(?:video|script)\b/i.exec(brief);
  if (!match) return undefined;
  const seconds = Math.round(Number(match[1] ?? match[3]) * (/^m/i.test(match[2] ?? match[4]) ? 60 : 1));
  return seconds >= 60 && seconds <= MAX_VIDEO_SECONDS ? seconds : undefined;
}
