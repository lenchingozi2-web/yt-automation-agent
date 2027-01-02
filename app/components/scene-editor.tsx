"use client";
import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowDown, ArrowUp, Clapperboard, Film, Image as ImageIcon, LoaderCircle, Plus, RefreshCw, Repeat, Search, Sparkles, Trash2, User, Wand2, X } from "lucide-react";
import Image from "next/image";
import { DEFAULT_HOST_A_VOICE, DEFAULT_HOST_B_VOICE, KOKORO_FEMALE_VOICES, KOKORO_MALE_VOICES, type AiBeatSource, type CustomFillMode, type Draft, type Scene } from "@/src/lib/studio";
import { MAX_VIDEO_SECONDS, MAX_VIDEO_SCENES } from "@/src/lib/studio-limits";
import { Modal, Notice, type Feedback } from "./studio-shell";
import { StudioPicker } from "./studio-picker";
import { DEFAULT_TEMPLATE, type DisplayType } from "@/src/lib/custom-video-templates";
import type { R2Asset } from "@/src/lib/studio-r2";
import { getSupabaseClient } from "@/src/lib/supabase";
import {
  applyAssetToScene,
  clearSceneManualAsset,
  isImageAssetKey,
  isSceneManuallyPinned,
  matchCustomVideoScenesDeterministic,
  normalizeCustomFillMode,
  sceneAssignedAssetKey,
  toLegacyFootageFillMode,
  unassignedStrictManualScenes,
  type MatchableR2Asset,
} from "@/src/lib/studio-custom-match";

const previewCache = new Map<string, string>();

function AssetThumbnail({ assetKey, mediaType, isPixabay, isAvatar, isMissing }: {
  assetKey?: string;
  mediaType?: R2Asset["media_type"];
  isPixabay?: boolean;
  isAvatar?: boolean;
  isMissing?: boolean;
}) {
  const isImage = !!assetKey && (mediaType === "image" || isImageAssetKey(assetKey));
  const [loaded, setLoaded] = useState<{ key: string; url: string } | null>(null);
  const cachedUrl = isImage && assetKey ? previewCache.get(assetKey) || "" : "";
  const src = cachedUrl || (isImage && assetKey && loaded?.key === assetKey ? loaded.url : "");

  useEffect(() => {
    if (!isImage || !assetKey || previewCache.has(assetKey)) return;
    let cancelled = false;
    void (async () => {
      try {
        const supabase = getSupabaseClient();
        const session = supabase ? (await supabase.auth.getSession()).data.session : null;
        if (!session?.access_token) return;
        const response = await fetch("/api/r2-assets?preview=" + encodeURIComponent(assetKey), {
          headers: { Authorization: "Bearer " + session.access_token },
        });
        if (!response.ok || cancelled) return;
        const url = URL.createObjectURL(await response.blob());
        previewCache.set(assetKey, url);
        if (!cancelled) setLoaded({ key: assetKey, url });
      } catch {
        // Fallback to icon cleanly when preview cannot be fetched.
      }
    })();
    return () => { cancelled = true; };
  }, [assetKey, isImage]);

  if (src) {
    // eslint-disable-next-line @next/next/no-img-element
    return <span className="scene-asset-thumb"><img src={src} alt="" /></span>;
  }
  if (isAvatar) return <span className="scene-asset-thumb is-avatar" aria-hidden="true"><User size={18} /></span>;
  if (isMissing) return <span className="scene-asset-thumb is-missing" aria-hidden="true"><AlertTriangle size={18} /></span>;
  if (isPixabay) return <span className="scene-asset-thumb is-pixabay" aria-hidden="true"><Sparkles size={18} /></span>;
  if (isImage) return <span className="scene-asset-thumb" aria-hidden="true"><ImageIcon size={18} /></span>;
  return <span className="scene-asset-thumb" aria-hidden="true"><Film size={18} /></span>;
}

function readableAssetLabel(assetKey: string, asset?: R2Asset): string {
  if (asset?.label) return asset.label;
  if (asset?.display_name) return asset.display_name;
  if (asset?.filename) return asset.filename;
  const base = assetKey.split("/").pop() || assetKey;
  return base.replace(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-/i, "") || base;
}

export function SceneEditor({ draft, assets, change, busy, close, save, regenerate, feedback, request }: {
  draft: Draft;
  assets: R2Asset[];
  change: (draft: Draft) => void;
  busy: string | null;
  close: () => void;
  save: () => void;
  regenerate: () => void;
  feedback: Feedback | null;
  request?: <T,>(path: string, init?: RequestInit) => Promise<T>;
}) {
  const [rematching, setRematching] = useState(false);
  const [matchStatus, setMatchStatus] = useState("");
  const [swapSceneIndex, setSwapSceneIndex] = useState<number | null>(null);
  const [swapQuery, setSwapQuery] = useState("");
  const working = busy === "save" || busy === "regenerate" || rematching;
  const isCustomVideo = draft.custom_creation === true && draft.podcast_mode !== true;
  const customFillMode = normalizeCustomFillMode(draft.custom_fill_mode, draft.footage_fill_mode || draft.template?.footage_fill_mode);

  const customClipAssets = useMemo(
    () => assets.filter((asset) => asset.folder === "custom-clips" && (asset.media_type === "image" || asset.media_type === "video" || /\.(png|jpe?g|webp|gif|mp4|mov|webm|m4v|mkv)$/i.test(asset.file_key))),
    [assets],
  );
  const assetByKey = useMemo(
    () => new Map(customClipAssets.map((asset) => [asset.key || asset.file_key, asset])),
    [customClipAssets],
  );
  const filteredSwapAssets = useMemo(() => {
    const terms = swapQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return customClipAssets;
    return customClipAssets.filter((asset) => {
      const hay = [asset.label, asset.display_name, asset.filename, asset.notes || "", ...(asset.tags || [])].join(" ").toLowerCase();
      return terms.every((term) => hay.includes(term));
    });
  }, [customClipAssets, swapQuery]);

  const missingStrictScenes = useMemo(
    () => (isCustomVideo && customFillMode === "strict_manual" ? unassignedStrictManualScenes(draft.scenes) : []),
    [isCustomVideo, customFillMode, draft.scenes],
  );

  function update(patch: Partial<Draft>) { change({ ...draft, ...patch }); }
  function updateScenes(scenes: Scene[]) {
    update({ scenes: scenes.map((scene, index) => ({ ...scene, scene_number: index + 1 })) });
  }
  function updateScene(index: number, patch: Partial<Scene>) {
    updateScenes(draft.scenes.map((scene, i) => i === index ? { ...scene, ...patch } : scene));
  }
  function replaceScene(index: number, nextScene: Scene) {
    updateScenes(draft.scenes.map((scene, i) => i === index ? nextScene : scene));
  }
  function updateBeat(sceneIndex: number, beatIndex: number, patch: Partial<NonNullable<Scene["ai_beats"]>[number]>) {
    const beats = draft.scenes[sceneIndex].ai_beats || [];
    updateScene(sceneIndex, { ai_beats: beats.map((beat) => beat.beat_index === beatIndex ? { ...beat, ...patch } : beat) });
  }
  const sourceLabel: Record<AiBeatSource, string> = { ai_t2v: "AI T2V", ai_i2v_chain: "AI I2V Chain", pixabay: "Pixabay", ken_burns: "Ken Burns", custom: "Custom" };
  function moveScene(index: number, offset: number) {
    const next = [...draft.scenes];
    const [scene] = next.splice(index, 1);
    next.splice(index + offset, 0, scene);
    updateScenes(next);
  }
  function changeCustomFillMode(nextMode: CustomFillMode) {
    update({ custom_fill_mode: nextMode, footage_fill_mode: toLegacyFootageFillMode(nextMode) });
    setMatchStatus("");
  }
  async function rematchAllScenes() {
    if (rematching) return;
    setRematching(true);
    setMatchStatus("");
    try {
      if (request) {
        const result = await request<{ ok: true; scenes: Scene[]; message?: string }>("/api/custom-video-match", {
          method: "POST",
          body: JSON.stringify({
            scenes: draft.scenes,
            custom_fill_mode: customFillMode,
            footage_fill_mode: toLegacyFootageFillMode(customFillMode),
          }),
        });
        update({ scenes: result.scenes, custom_fill_mode: customFillMode, footage_fill_mode: toLegacyFootageFillMode(customFillMode) });
        setMatchStatus(result.message || "Re-matched scenes while preserving manual pins.");
        return;
      }
      throw new Error("local");
    } catch {
      const catalog: MatchableR2Asset[] = customClipAssets.map((asset) => ({
        key: asset.key || asset.file_key,
        label: asset.label || asset.display_name || asset.filename,
        tags: asset.tags || [],
        notes: asset.notes || "",
        filename: asset.filename || asset.file_key,
        media_type: asset.media_type,
      }));
      const matched = matchCustomVideoScenesDeterministic(draft.scenes, catalog, customFillMode);
      update({ scenes: matched, custom_fill_mode: customFillMode, footage_fill_mode: toLegacyFootageFillMode(customFillMode) });
      setMatchStatus("Re-matched scenes locally using labels & tags (manual pins preserved).");
    } finally {
      setRematching(false);
    }
  }

  const safeClose = () => { if (!working) close(); };
  const template = draft.template || DEFAULT_TEMPLATE;
  const podcastCutawayShort = draft.podcast_cutaway_mode === "verified_only" ? "Verified Only" : draft.podcast_cutaway_mode === "hosts_only" ? "Studio Only" : "Verified Assets + Pixabay";
  const podcastDisplayShort = draft.podcast_display_mode === "popup_callout" ? "Pop-Up" : draft.podcast_display_mode === "detail_pip" ? "Detail PiP" : "Showcase";

  return <Modal titleId="editor-title" close={safeClose} className="editor-dialog">
    <header className="dialog-header">
      <div><p>{draft.scenes.length} {draft.scenes.length === 1 ? "scene" : "scenes"}</p><h2 id="editor-title">Scene editor</h2></div>
      <button className="icon-button" disabled={working} aria-label="Close editor" onClick={safeClose}><X size={20} /></button>
    </header>
    <form className="editor-form" onSubmit={(event) => { event.preventDefault(); save(); }}>
      <div className="editor-body">
        {draft.duration_seconds > 720 && <p className="review-note">Long-form production: all scenes will be joined into one continuous, full-quality MP4. A single approval is required before YouTube upload. Storage space and rendering time increase with length.</p>}
        <fieldset disabled={working} className="editor-details">
          <label className="editor-wide">Title<input required maxLength={100} value={draft.title} onChange={(event) => update({ title: event.target.value })} /></label>
          <label>Format<StudioPicker value={draft.format} onChange={(value) => update({ format: value as Draft["format"] })} options={[{ value: "16:9", label: "Landscape (16:9)" }, { value: "9:16", label: "Portrait (9:16)" }]} ariaLabel="Format" /></label>
          {draft.podcast_mode ? <p className="review-note editor-wide">Audio-driven · source length · no duration cap</p> : <label>Target duration (seconds)<input type="number" min={60} max={MAX_VIDEO_SECONDS} required value={draft.duration_seconds || ""} onChange={(event) => update({ duration_seconds: Number(event.target.value) })} /></label>}
          <label className="editor-wide">Description{draft.podcast_mode && <small>Required for Podcast episodes</small>}<textarea rows={3} maxLength={5000} required={draft.podcast_mode === true} value={draft.description} onChange={(event) => update({ description: event.target.value })} /></label>
          <label className="editor-wide">Thumbnail headline<input maxLength={90} value={draft.thumbnail_title ?? ""} placeholder={draft.title}
            onChange={(event) => update({ thumbnail_title: event.target.value })} /></label>
          <label className="editor-wide">Thumbnail source
            <StudioPicker
              value={draft.thumbnail_mode === "video_frame" ? "video_frame" : "brand"}
              onChange={(value) => update({ thumbnail_mode: value === "video_frame" ? "video_frame" : "brand" })}
              options={[
                { value: "brand", label: "Brand Thumbnail (LenxiQ cover art)" },
                { value: "video_frame", label: "Auto-generated from Video (sharpest frame)" },
              ]}
              ariaLabel="Thumbnail source"
            />
            <small>{draft.thumbnail_mode === "video_frame" ? "Extracts the sharpest, cleanest non-black frame directly from the rendered video." : "Uses the LenxiQ branded thumbnail layout (or your selected custom thumbnail image below)."}</small>
          </label>
          {isCustomVideo && <label className="editor-wide">Custom thumbnail image<StudioPicker value={draft.thumbnail_asset_key || ""} onChange={(value) => update({ thumbnail_asset_key: value || undefined })} options={[{ value: "", label: "Use LenxiQ branded thumbnail" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Custom thumbnail image" /><small>Upload an image in Assets → Custom Clips, then select it here. The headline remains available for the branded fallback.</small></label>}
          <label className="editor-wide">Tags <small>Separated by commas</small><input value={draft.tags.join(",")}
            onChange={(event) => update({ tags: event.target.value.split(",") })} /></label>
          {draft.custom_creation && <>
            <label>Reusable avatar<StudioPicker value={draft.avatar_mode || "off"} onChange={(value) => update({ avatar_mode: value as Draft["avatar_mode"] })} options={[{ value: "off", label: "Off" }, { value: "pip", label: "PiP" }, { value: "full-scene", label: "Full-Scene" }]} ariaLabel="Reusable avatar" /></label>
            <label>Reusable avatar asset<StudioPicker value={draft.avatar_asset_key || ""} onChange={(value) => update({ avatar_asset_key: value || undefined })} options={[{ value: "", label: "Use generated presenter when needed" }, ...assets.filter((asset) => asset.folder === "avatars").map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Reusable avatar asset" /></label>
            <label>Background audio<StudioPicker value={draft.audio_track_key || ""} onChange={(value) => update({ audio_track_key: value || undefined })} options={[{ value: "", label: "No background track" }, ...assets.filter((asset) => asset.folder === "audio-library").map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Audio library track" /><small>Mixed beneath narration. Upload audio in Assets → Audio Library; Podcast uploads are source recordings for Podcast Studio.</small></label>
            {isCustomVideo && <label>Unmatched scenes<StudioPicker value={customFillMode} onChange={(value) => changeCustomFillMode(value as CustomFillMode)} options={[{ value: "smart_pixabay", label: "Smart + Pixabay (default)" }, { value: "custom_only_cycle", label: "Custom only (Cycle)" }, { value: "strict_manual", label: "Strict manual" }]} ariaLabel="Unmatched scene fallback mode" /><small>{customFillMode === "smart_pixabay" ? "Semantically matched R2 clips first; Pixabay fills gaps." : customFillMode === "custom_only_cycle" ? "R2 clips only, intelligently cycled with varied framing." : "Only explicitly assigned assets; warns on unassigned scenes."}</small></label>}
            {!draft.podcast_mode && <label className="checkbox editor-wide"><input type="checkbox" checked={draft.youtube_library === true} onChange={(event) => update({ youtube_library: event.target.checked })} /> Use my YouTube library for Custom Video backgrounds <small>Only your recorded Studio uploads are eligible; unavailable clips fall back to the normal library.</small></label>}
            {draft.podcast_mode && <>
              <div className="editor-wide" style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "12px" }} aria-label="Podcast Studio two-host stage preview">
                <div style={{ minWidth: 0 }}><Image src="/assets/avatars/user_host_avatar.jpg" alt="User host avatar" width={640} height={360} style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong style={{ display: "block", overflowWrap: "anywhere" }}>{draft.host_a_name || "Host A"}</strong><small style={{ display: "block", overflowWrap: "anywhere" }}>Male Kokoro · {draft.host_a_voice || DEFAULT_HOST_A_VOICE}</small></div>
                <div style={{ minWidth: 0 }}><Image src="/assets/avatars/female_co_presenter.jpg" alt="Female co-presenter avatar" width={640} height={360} style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong style={{ display: "block", overflowWrap: "anywhere" }}>{draft.host_b_name || "Host B"}</strong><small style={{ display: "block", overflowWrap: "anywhere" }}>Female Kokoro · {draft.host_b_voice || DEFAULT_HOST_B_VOICE}</small></div>
              </div>
              <label>Host A voice (Male Kokoro)<StudioPicker value={draft.host_a_voice || DEFAULT_HOST_A_VOICE} onChange={(value) => update({ host_a_voice: value || DEFAULT_HOST_A_VOICE })} options={KOKORO_MALE_VOICES.map((v) => ({ value: v.id, label: v.label }))} ariaLabel="Host A male Kokoro voice" /></label>
              <label>Host B voice (Female Kokoro)<StudioPicker value={draft.host_b_voice || DEFAULT_HOST_B_VOICE} onChange={(value) => update({ host_b_voice: value || DEFAULT_HOST_B_VOICE })} options={KOKORO_FEMALE_VOICES.map((v) => ({ value: v.id, label: v.label }))} ariaLabel="Host B female Kokoro voice" /></label>
              <label>Uploaded podcast audio <small>Optional fallback</small><StudioPicker value={draft.podcast_source_key || ""} onChange={(value) => update({ podcast_source_key: value || undefined, podcast_script_mode: value ? "uploaded_audio" : "dual_kokoro" })} options={[{ value: "", label: "Synthesize Dual-Host Kokoro from script (default)" }, ...assets.filter((asset) => asset.folder === "podcasts").map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Podcast source audio" /><small>Leave blank for Dual-Host Kokoro; or pick an uploaded MP3/WAV/M4A recording.</small></label>
              <label>Host A user presenter<StudioPicker value={draft.podcast_host_a_asset_key || "avatars/user_host_avatar.jpg"} onChange={(value) => update({ podcast_host_a_asset_key: value || "avatars/user_host_avatar.jpg" })} options={[{ value: "avatars/user_host_avatar.jpg", label: "LenxiQ user host" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/user_host_avatar.jpg").map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Host A user presenter" /></label>
              <label>Host B female presenter<StudioPicker value={draft.podcast_host_b_asset_key || "avatars/female_co_presenter.jpg"} onChange={(value) => update({ podcast_host_b_asset_key: value || "avatars/female_co_presenter.jpg" })} options={[{ value: "avatars/female_co_presenter.jpg", label: "Female co-presenter" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/female_co_presenter.jpg").map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Host B female presenter" /></label>
              <div className="control-grid editor-wide">
                <label>Host A name<input maxLength={80} value={draft.host_a_name || "Host A"} onChange={(event) => update({ host_a_name: event.target.value })} /></label>
                <label>Host B name<input maxLength={80} value={draft.host_b_name || "Host B"} onChange={(event) => update({ host_b_name: event.target.value })} /></label>
                <label>Speaker count<StudioPicker value={String(draft.speaker_count || 2)} onChange={(value) => update({ speaker_count: value === "1" ? 1 : 2 })} options={[{ value: "2", label: "Two speakers" }, { value: "1", label: "Solo host" }]} ariaLabel="Speaker count" /></label>
                <label>Studio theme<StudioPicker value={draft.studio_theme || "warm_studio"} onChange={(value) => update({ studio_theme: value as Draft["studio_theme"] })} options={[{ value: "warm_studio", label: "Warm Studio" }, { value: "obsidian_studio", label: "Obsidian Studio" }, { value: "daylight_loft", label: "Daylight Loft" }]} ariaLabel="Studio theme" /></label>
              </div>
              <details className="editor-wide studio-visual-settings">
                <summary><span>Studio &amp; Visual Settings</span><span className="studio-visual-summary-line">{draft.format} · {podcastCutawayShort} · {podcastDisplayShort} · MuseTalk {draft.lipsync_enabled !== false ? "On" : "Off"}</span></summary>
              <label>Cutaway mode<StudioPicker value={draft.podcast_cutaway_mode || "verified_and_pixabay"} onChange={(value) => update({ podcast_cutaway_mode: value as Draft["podcast_cutaway_mode"] })} options={[{ value: "verified_and_pixabay", label: "Strict Verified Assets + Pixabay" }, { value: "verified_only", label: "Verified Assets Only" }, { value: "hosts_only", label: "Studio Only" }]} ariaLabel="Cutaway mode" /><small>Strict negative-tag filtering blocks look-alike slides; Pixabay never replaces specific anatomy/histology.</small></label>
              <label>Default display style<StudioPicker value={draft.podcast_display_mode || "showcase_panel"} onChange={(value) => update({ podcast_display_mode: value as Draft["podcast_display_mode"] })} options={[{ value: "showcase_panel", label: "Over-the-Shoulder Showcase (default)" }, { value: "popup_callout", label: "Pop-Up Callout" }, { value: "detail_pip", label: "Detail + Host PiP" }]} ariaLabel="Default cutaway display style" /><small>Hosts stay live on screen — never a static slideshow.</small></label>
                <label className="checkbox"><input type="checkbox" checked={draft.lipsync_enabled !== false} onChange={(event) => update({ lipsync_enabled: event.target.checked })} /> Lip-Sync (MuseTalk v1.5 · selective on-camera turns)</label>
              </details>
              <details className="editor-wide"><summary>Advanced studio plates</summary><div className="control-grid">
                <label>Wide room plate<StudioPicker value={draft.studio_wide_asset_key || ""} onChange={(value) => update({ studio_wide_asset_key: value || undefined })} options={[{ value: "", label: "Generated cohesive room" }, ...assets.filter((asset) => /\.(png|jpe?g|webp|mp4|webm)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Wide room plate" /></label>
                <label>Host A talking loop<StudioPicker value={draft.host_a_talk_asset_key || ""} onChange={(value) => update({ host_a_talk_asset_key: value || undefined })} options={[{ value: "", label: "Use avatar" }, ...assets.filter((asset) => /\.(mp4|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Host A talking loop" /></label>
                <label>Host B talking loop<StudioPicker value={draft.host_b_talk_asset_key || ""} onChange={(value) => update({ host_b_talk_asset_key: value || undefined })} options={[{ value: "", label: "Use avatar" }, ...assets.filter((asset) => /\.(mp4|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="Host B talking loop" /></label>
                <label className="checkbox"><input type="checkbox" checked={draft.show_waveform !== false} onChange={(event) => update({ show_waveform: event.target.checked })} /> Show compact waveform</label>
                <label className="checkbox"><input type="checkbox" checked={draft.show_captions !== false} onChange={(event) => update({ show_captions: event.target.checked })} /> Show synced captions</label>
                <label className="checkbox"><input type="checkbox" checked={draft.listener_reactions !== false} onChange={(event) => update({ listener_reactions: event.target.checked })} /> Listener reactions</label>
                <label className="checkbox"><input type="checkbox" checked={draft.audio_mastering !== false} onChange={(event) => update({ audio_mastering: event.target.checked })} /> Broadcast audio mastering</label>
              </div></details>
            </>}
          </>}
          {draft.ai_cinema_mode === true && !draft.podcast_mode && (
            <label className="checkbox editor-wide">
              <input type="checkbox" checked={draft.ai_lipsync_enabled === true} onChange={(event) => update({ ai_lipsync_enabled: event.target.checked })} />
              <span>Talking Close-Up Lip-Sync (MuseTalk v1.5) <small>Opt-in · Only lip-syncs beats marked Talking Close-Up or <code>[TALK]</code>; skips gracefully if no clear frontal face is found.</small></span>
            </label>
          )}
        </fieldset>
        {!!draft.sources?.length && <details className="preview-sources">
          <summary>Research sources for the generated draft</summary>
          <ul>{draft.sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ul>
        </details>}
        {isCustomVideo && <section className="scene-match-toolbar" aria-label="Storyboard asset matching">
          <div className="scene-match-toolbar-info">
            <strong>Storyboard visual matching</strong>
            <small>{customClipAssets.length} R2 custom {customClipAssets.length === 1 ? "asset" : "assets"} available · manual pins stay locked</small>
          </div>
          <button type="button" className="button button-secondary" disabled={working} onClick={() => void rematchAllScenes()}>
            {rematching ? <LoaderCircle className="spinner" size={15} /> : <Wand2 size={15} />} Re-match all scenes
          </button>
        </section>}
        {matchStatus && <p className="r2-success scene-match-status" role="status">{matchStatus}</p>}
        {missingStrictScenes.length > 0 && <div className="strict-manual-warning" role="alert">
          <AlertTriangle size={17} aria-hidden="true" />
          <div>
            <strong>Strict manual mode: unassigned scenes</strong>
            <p>Assign an R2 asset to scene{missingStrictScenes.length === 1 ? "" : "s"} {missingStrictScenes.join(", ")} or switch Unmatched scenes to Smart + Pixabay / Custom only (Cycle).</p>
          </div>
        </div>}
        {draft.custom_creation && <section className="scene-layout-panel"><div className="scene-pills">{template.scene_layouts.map((layout, index) => <button type="button" key={layout.key} className="scene-pill" onClick={() => document.getElementById(`scene-${index}`)?.scrollIntoView({ behavior: "smooth", block: "start" })}><strong>{layout.key}</strong><small>{layout.start}–{layout.end}s · {layout.display_type.replaceAll("_", " ")}</small></button>)}</div></section>}
        <fieldset disabled={working} className="editor-scenes">
          <legend>Narration and footage</legend>
          {draft.scenes.map((scene, index) => {
            const assignedKey = sceneAssignedAssetKey(scene);
            const matchedAsset = assignedKey ? assetByKey.get(assignedKey) : undefined;
            const isAvatar = scene.avatar_full === true || scene.source_override === "avatar_full";
            const isManual = !!assignedKey && isSceneManuallyPinned(scene);
            const isPixabay = !assignedKey && !isAvatar && (scene.asset_match_source === "pixabay_fallback" || scene.source_override === "pixabay_fallback" || customFillMode === "smart_pixabay");
            const isUnassignedStrict = !assignedKey && !isAvatar && customFillMode === "strict_manual";
            const badgeKind = isAvatar ? "avatar" : isManual ? "manual" : assignedKey ? "matched" : isUnassignedStrict ? "missing" : "pixabay";
            const badgeText = isAvatar ? "Avatar" : isManual ? "Manual" : assignedKey ? "Matched" : isUnassignedStrict ? "Unassigned" : "Pixabay";
            const badgeTitle = scene.asset_match_source === "semantic_llm"
              ? "Matched by AI semantic planner"
              : scene.asset_match_source === "semantic_keyword"
                ? "Matched by label/tag keyword scoring"
                : scene.asset_match_source === "custom_cycle"
                  ? "Cycled R2 clip with varied framing"
                  : isManual ? "Manually pinned asset" : badgeText;
            const previewTitle = isAvatar
              ? "Full-scene avatar"
              : assignedKey
                ? readableAssetLabel(assignedKey, matchedAsset)
                : isUnassignedStrict
                  ? "No asset assigned"
                  : "Pixabay topic-matched stock";
            const previewMeta = isAvatar
              ? "Uses your selected avatar asset"
              : assignedKey
                ? (scene.asset_match_reason || (matchedAsset?.tags?.length ? matchedAsset.tags.slice(0, 4).join(" · ") : matchedAsset?.filename || assignedKey))
                : isUnassignedStrict
                  ? "Tap Swap asset to assign a clip or image"
                  : (scene.search_queries.filter(Boolean).slice(0, 2).join(" · ") || "Automatic topic-matched b-roll");
            const isSwapping = swapSceneIndex === index;

            return <section className="scene" key={index} aria-labelledby={`scene-${index}`}>
              <div className="scene-top">
                <h3 id={`scene-${index}`}>Scene {index + 1}</h3>
                <div className="scene-tools">
                  <button type="button" className="icon-button" aria-label={`Move scene ${index + 1} up`} disabled={index === 0} onClick={() => moveScene(index, -1)}><ArrowUp size={17} /></button>
                  <button type="button" className="icon-button" aria-label={`Move scene ${index + 1} down`} disabled={index === draft.scenes.length - 1} onClick={() => moveScene(index, 1)}><ArrowDown size={17} /></button>
                  <button type="button" className="icon-button danger" aria-label={`Delete scene ${index + 1}`} onClick={() => updateScenes(draft.scenes.filter((_, i) => i !== index))}><Trash2 size={16} /></button>
                </div>
              </div>
              {isCustomVideo && <div className="scene-asset-preview">
                <div className="scene-asset-preview-row">
                  <AssetThumbnail assetKey={assignedKey} mediaType={matchedAsset?.media_type} isPixabay={isPixabay} isAvatar={isAvatar} isMissing={isUnassignedStrict} />
                  <div className="scene-asset-info">
                    <div className="scene-asset-title-line">
                      <strong title={previewTitle}>{previewTitle}</strong>
                      <span className={`match-badge match-badge-${badgeKind}`} title={badgeTitle}>{badgeText}</span>
                    </div>
                    <small>{previewMeta}</small>
                  </div>
                  <button type="button" className="button button-secondary scene-swap-trigger" onClick={() => { setSwapSceneIndex(isSwapping ? null : index); setSwapQuery(""); }}>
                    <Repeat size={14} /> {isSwapping ? "Close" : "Swap asset"}
                  </button>
                </div>
                {isSwapping && <div className="scene-swap-drawer" role="region" aria-label={`Choose asset for scene ${index + 1}`}>
                  <label className="queue-search scene-swap-search">
                    <Search size={14} aria-hidden="true" />
                    <input type="search" value={swapQuery} placeholder="Filter R2 clips by label, tag, or filename…" onChange={(event) => setSwapQuery(event.target.value)} />
                  </label>
                  <div className="scene-swap-list">
                    <button type="button" className="scene-swap-option" onClick={() => { replaceScene(index, clearSceneManualAsset(scene, customFillMode)); setSwapSceneIndex(null); }}>
                      <span className="scene-swap-option-title"><Sparkles size={14} /> {customFillMode === "smart_pixabay" ? "Use Pixabay stock fallback" : "Clear manual pin"}</span>
                      <small>{customFillMode === "smart_pixabay" ? "Fill this scene with topic-matched stock footage" : "Leave unassigned or allow auto-matching"}</small>
                    </button>
                    {filteredSwapAssets.map((asset) => {
                      const key = asset.key || asset.file_key;
                      const label = asset.label || asset.display_name || asset.filename;
                      const selected = assignedKey === key;
                      return <button type="button" key={key} className={"scene-swap-option" + (selected ? " is-selected" : "")} onClick={() => {
                        replaceScene(index, applyAssetToScene(scene, key, "manual", { manualPin: true, reason: `Pinned ${label}` }));
                        setSwapSceneIndex(null);
                      }}>
                        <span className="scene-swap-option-title">
                          {asset.media_type === "image" ? <ImageIcon size={14} /> : <Film size={14} />}
                          <span>{label}</span>
                        </span>
                        <small>{asset.tags?.length ? asset.tags.slice(0, 4).join(", ") : asset.filename}</small>
                      </button>;
                    })}
                    {!filteredSwapAssets.length && <p className="storage-caption">No custom clips match that filter. Upload clips in Assets → Clips.</p>}
                  </div>
                </div>}
              </div>}
              {scene.chapter_title && <label>Chapter title<input value={scene.chapter_title} maxLength={80}
                onChange={(event) => updateScene(index, { chapter_title: event.target.value })} /></label>}
              <label>Narration<textarea rows={3} required value={scene.narration} onChange={(event) => updateScene(index, { narration: event.target.value })} /></label>
              {scene.visual_notes !== undefined && <label>Visual directions <small>Not spoken aloud; review search terms below</small><textarea rows={2} value={scene.visual_notes} onChange={(event) => updateScene(index, { visual_notes: event.target.value })} /></label>}
              <label>Footage search terms <small>Separated by commas</small><input value={scene.search_queries.join(",")}
                onChange={(event) => updateScene(index, { search_queries: event.target.value.split(",") })} /></label>
              {draft.custom_creation && <div className="scene-layout-controls"><label>Display<StudioPicker value={template.scene_layouts[index]?.display_type || "fullscreen_clip"} onChange={(value) => { const layouts = [...template.scene_layouts]; layouts[index] = { ...(layouts[index] || DEFAULT_TEMPLATE.scene_layouts[0]), display_type: value as DisplayType }; update({ template: { ...template, scene_layouts: layouts } }); }} options={[{value:"zoom_punch",label:"Zoom punch"},{value:"fullscreen_clip",label:"Fullscreen clip"},{value:"text_callout_card",label:"Text callout card"}]} ariaLabel="Display type" /></label></div>}
              {draft.custom_creation && <details className="scene-advanced-override"><summary>Advanced scene source override</summary><div className="scene-custom-assets">
                <label>Scene source override<StudioPicker value={scene.source_override || ""} onChange={(value) => updateScene(index, { source_override: (value || undefined) as Scene["source_override"] })} options={[{ value: "", label: "Automatic source" }, { value: "custom_image", label: "Custom image (Ken Burns)" }, { value: "custom_clip", label: "Custom clip (loop/trim)" }, { value: "avatar_full", label: "Full-scene avatar" }, { value: "pixabay_fallback", label: "Pixabay fallback" }]} ariaLabel="Scene source override" /></label>
                {(scene.source_override === "custom_image" || scene.custom_image) && <label>R2 image<StudioPicker value={scene.custom_image || ""} onChange={(value) => value ? replaceScene(index, applyAssetToScene(scene, value, "manual", { manualPin: true })) : updateScene(index, { custom_image: undefined, r2_asset_key: undefined, asset_manual_pin: false })} options={[{ value: "", label: "Choose an image…" }, ...customClipAssets.filter((asset) => asset.media_type === "image" || /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="R2 image" /></label>}
                {(scene.source_override === "custom_clip" || scene.custom_clip) && <label>R2 clip<StudioPicker value={scene.custom_clip || ""} onChange={(value) => value ? replaceScene(index, applyAssetToScene(scene, value, "manual", { manualPin: true })) : updateScene(index, { custom_clip: undefined, r2_asset_key: undefined, asset_manual_pin: false })} options={[{ value: "", label: "Choose a clip…" }, ...customClipAssets.filter((asset) => asset.media_type === "video" || /\.(mp4|mov|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.label || asset.display_name }))]} ariaLabel="R2 clip" /></label>}
                <label className="checkbox"><input type="checkbox" checked={scene.pixabay_fallback === true} onChange={(event) => updateScene(index, { pixabay_fallback: event.target.checked })} /> Allow Pixabay if the custom source is unavailable</label>
              </div></details>}
              {!!scene.ai_beats?.length && <section className="ai-beats" aria-label={`AI visual beats for scene ${index + 1}`}><h4>AI storyboard beats <small>Tap a source to save credits</small></h4>{scene.ai_beats.map((beat) => <details className="ai-beat" key={beat.beat_index} open><summary><span>Beat {beat.beat_index + 1} · {beat.duration_sec}s{beat.talking_closeup ? " · Lip-Sync" : ""}</span><span className="source-badge">{sourceLabel[beat.source]}</span></summary><label>Visual prompt<textarea rows={2} value={beat.prompt} onChange={(event) => updateBeat(index, beat.beat_index, { prompt: event.target.value })} /></label><div className="beat-actions">{(["ai_t2v", "ai_i2v_chain", "pixabay", "ken_burns"] as AiBeatSource[]).map((source) => <button type="button" className="text-button" key={source} aria-pressed={beat.source === source} onClick={() => updateBeat(index, beat.beat_index, { source })}>{sourceLabel[source]}</button>)}{draft.ai_lipsync_enabled === true && (beat.source === "ai_t2v" || beat.source === "ai_i2v_chain") && <button type="button" className="text-button" aria-pressed={beat.talking_closeup === true} onClick={() => updateBeat(index, beat.beat_index, { talking_closeup: !beat.talking_closeup })}>Talking close-up</button>}</div></details>)}</section>}
            </section>;
          })}
          <button type="button" className="button button-secondary" disabled={draft.scenes.length >= MAX_VIDEO_SCENES} onClick={() => updateScenes([
            ...draft.scenes, { scene_number: draft.scenes.length + 1, narration: "", search_queries: ["cinematic b-roll"] },
          ])}><Plus size={17} /> Add scene</button>
        </fieldset>
      </div>
      <footer className="dialog-footer editor-footer">
        <Notice feedback={feedback} />
        <div>
          {!draft.podcast_mode && <button type="button" className="button button-secondary" disabled={working} onClick={regenerate}>
            {busy === "regenerate" ? <LoaderCircle className="spinner" size={17} /> : <RefreshCw size={17} />} Regenerate script
          </button>}
          <button className="button button-primary" disabled={working || !draft.scenes.length || missingStrictScenes.length > 0 || (draft.podcast_mode === true && draft.podcast_script_mode === "uploaded_audio" && !draft.podcast_source_key)}>
            {busy === "save" ? <LoaderCircle className="spinner" size={17} /> : <Clapperboard size={17} />} {busy === "save" ? "Queuing…" : draft.podcast_mode ? "Save / Render Podcast" : "Approve & render"}
          </button>
        </div>
      </footer>
    </form>
  </Modal>;
}
