export type ClipAudioMode = "keep_native" | "replace_tts" | "hybrid";
export type FootageFillMode = "custom_only" | "auto_fill_shortage" | "augment_scenes";
export type DisplayType = "zoom_punch" | "fullscreen_clip" | "clip_with_pip" | "text_callout_card";
export type Motion = "slow_zoom_in" | "none";
export type TransitionIn = "cut" | "slide_left" | "crossfade" | "zoom";
export type SceneLayout = {
  scene_number: number; key: string; start: number; end: number; display_type: DisplayType;
  motion: Motion; transition_in: TransitionIn; caption_position: "center" | "bottom"; overlay_text_style: string;
};
export type CustomVideoTemplate = {
  id?: string; user_id?: string | null; name: string; aspect_ratio: "16:9" | "9:16";
  fit_mode: "fill" | "fit"; avatar_placement: "off" | "pip" | "full-scene";
  clip_audio_mode: ClipAudioMode; music_volume: number; music_ducking: number; footage_fill_mode: FootageFillMode; watermark_enabled: boolean;
  scene_layouts: SceneLayout[]; created_at?: string; updated_at?: string;
};

export const DEFAULT_TEMPLATE: CustomVideoTemplate = {
  name: "Ad-Style Promo 9:16", aspect_ratio: "9:16", fit_mode: "fill", avatar_placement: "pip",
  clip_audio_mode: "hybrid", music_volume: 0.18, music_ducking: 12, footage_fill_mode: "auto_fill_shortage", watermark_enabled: true,
  scene_layouts: [
    { scene_number: 1, key: "hook", start: 0, end: 3, display_type: "zoom_punch", motion: "slow_zoom_in", transition_in: "cut", caption_position: "center", overlay_text_style: "bold hook headline" },
    { scene_number: 2, key: "demo", start: 3, end: 12, display_type: "fullscreen_clip", motion: "none", transition_in: "slide_left", caption_position: "bottom", overlay_text_style: "minimal lower-third" },
    { scene_number: 3, key: "callout", start: 12, end: 20, display_type: "clip_with_pip", motion: "slow_zoom_in", transition_in: "crossfade", caption_position: "bottom", overlay_text_style: "bold benefit callout card" },
    { scene_number: 4, key: "cta", start: 20, end: 25, display_type: "text_callout_card", motion: "none", transition_in: "zoom", caption_position: "center", overlay_text_style: "high-contrast CTA card" },
  ],
};
const layouts = new Set<DisplayType>(["zoom_punch", "fullscreen_clip", "clip_with_pip", "text_callout_card"]);
const motions = new Set<Motion>(["slow_zoom_in", "none"]);
const transitions = new Set<TransitionIn>(["cut", "slide_left", "crossfade", "zoom"]);
export function validateTemplate(value: unknown): CustomVideoTemplate {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Template must be a JSON object.");
  const input = value as Record<string, unknown>;
  const name = typeof input.name === "string" ? input.name.trim().slice(0, 120) : "";
  if (!name) throw new Error("Template name is required.");
  const aspect_ratio = input.aspect_ratio === "16:9" ? "16:9" : input.aspect_ratio === "9:16" ? "9:16" : null;
  if (!aspect_ratio) throw new Error("aspect_ratio must be 16:9 or 9:16.");
  const clip_audio_mode = input.clip_audio_mode;
  if (clip_audio_mode !== "keep_native" && clip_audio_mode !== "replace_tts" && clip_audio_mode !== "hybrid") throw new Error("clip_audio_mode is invalid.");
  const footage_fill_mode: FootageFillMode = input.footage_fill_mode === "custom_only" || input.footage_fill_mode === "augment_scenes" ? input.footage_fill_mode : "auto_fill_shortage";
  const raw = Array.isArray(input.scene_layouts) ? input.scene_layouts : [];
  if (!raw.length || raw.length > 32) throw new Error("scene_layouts must contain 1–32 scenes.");
  const scene_layouts = raw.map((item, index) => {
    if (!item || typeof item !== "object") throw new Error(`Scene layout ${index + 1} is invalid.`);
    const row = item as Record<string, unknown>;
    if (!layouts.has(row.display_type as DisplayType) || !motions.has(row.motion as Motion) || !transitions.has(row.transition_in as TransitionIn)) throw new Error(`Scene layout ${index + 1} has an unsupported display, motion, or transition.`);
    if (!Number.isFinite(Number(row.start)) || !Number.isFinite(Number(row.end)) || Number(row.end) <= Number(row.start)) throw new Error(`Scene layout ${index + 1} timing is invalid.`);
    return { scene_number: index + 1, key: typeof row.key === "string" ? row.key.slice(0, 32) : `scene-${index + 1}`, start: Number(row.start), end: Number(row.end), display_type: row.display_type as DisplayType, motion: row.motion as Motion, transition_in: row.transition_in as TransitionIn, caption_position: (row.caption_position === "bottom" ? "bottom" : "center") as "center" | "bottom", overlay_text_style: typeof row.overlay_text_style === "string" ? row.overlay_text_style.slice(0, 120) : "minimal" };
  });
  const rawMusicVolume = Number(input.music_volume);
  const music_volume = Number.isFinite(rawMusicVolume) ? Math.min(1, Math.max(0, rawMusicVolume)) : 0.18;
  const rawMusicDucking = Number(input.music_ducking);
  const music_ducking = Number.isFinite(rawMusicDucking) && rawMusicDucking !== 0 ? Math.min(24, Math.max(1, rawMusicDucking)) : 12;
  return { name, aspect_ratio, fit_mode: input.fit_mode === "fit" ? "fit" : "fill", avatar_placement: input.avatar_placement === "off" || input.avatar_placement === "full-scene" ? input.avatar_placement : "pip", clip_audio_mode, music_volume, music_ducking, footage_fill_mode, watermark_enabled: input.watermark_enabled !== false, scene_layouts };
}
