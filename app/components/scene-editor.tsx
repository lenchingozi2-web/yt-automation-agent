import { ArrowDown, ArrowUp, Clapperboard, LoaderCircle, Plus, RefreshCw, Trash2, X } from "lucide-react";
import Image from "next/image";
import type { AiBeatSource, Draft, Scene } from "@/src/lib/studio";
import { MAX_VIDEO_SECONDS, MAX_VIDEO_SCENES } from "@/src/lib/studio-limits";
import { Modal, Notice, type Feedback } from "./studio-shell";
import { StudioPicker } from "./studio-picker";
import { DEFAULT_TEMPLATE, type DisplayType } from "@/src/lib/custom-video-templates";

export function SceneEditor({ draft, assets, change, busy, close, save, regenerate, feedback }: {
  draft: Draft; assets: { file_key: string; folder: string; display_name: string }[]; change: (draft: Draft) => void; busy: string | null; close: () => void; save: () => void;
  regenerate: () => void; feedback: Feedback | null;
}) {
  const working = busy === "save" || busy === "regenerate";
  function update(patch: Partial<Draft>) { change({ ...draft, ...patch }); }
  function updateScenes(scenes: Scene[]) {
    update({ scenes: scenes.map((scene, index) => ({ ...scene, scene_number: index + 1 })) });
  }
  function updateScene(index: number, patch: Partial<Scene>) {
    updateScenes(draft.scenes.map((scene, i) => i === index ? { ...scene, ...patch } : scene));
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
  const safeClose = () => { if (!working) close(); };
  const template = draft.template || DEFAULT_TEMPLATE;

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
          {draft.custom_creation && !draft.podcast_mode && <label className="editor-wide">Custom thumbnail image<StudioPicker value={draft.thumbnail_asset_key || ""} onChange={(value) => update({ thumbnail_asset_key: value || undefined })} options={[{ value: "", label: "Use LenxiQ branded thumbnail" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Custom thumbnail image" /><small>Upload an image in Assets → Custom Clips, then select it here. The headline remains available for the branded fallback.</small></label>}
          <label className="editor-wide">Tags <small>Separated by commas</small><input value={draft.tags.join(",")}
            onChange={(event) => update({ tags: event.target.value.split(",") })} /></label>
          {draft.custom_creation && <>
            <label>Reusable avatar<StudioPicker value={draft.avatar_mode || "off"} onChange={(value) => update({ avatar_mode: value as Draft["avatar_mode"] })} options={[{ value: "off", label: "Off" }, { value: "pip", label: "PiP" }, { value: "full-scene", label: "Full-Scene" }]} ariaLabel="Reusable avatar" /></label>
            <label>Reusable avatar asset<StudioPicker value={draft.avatar_asset_key || ""} onChange={(value) => update({ avatar_asset_key: value || undefined })} options={[{ value: "", label: "Use generated presenter when needed" }, ...assets.filter((asset) => asset.folder === "avatars").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Reusable avatar asset" /></label>
            <label>Background audio<StudioPicker value={draft.audio_track_key || ""} onChange={(value) => update({ audio_track_key: value || undefined })} options={[{ value: "", label: "No background track" }, ...assets.filter((asset) => asset.folder === "audio-library").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Audio library track" /><small>Mixed beneath narration. Upload audio in Assets → Audio Library; Podcast uploads are source recordings for Podcast Studio.</small></label>
            {!draft.podcast_mode && <label className="checkbox editor-wide"><input type="checkbox" checked={draft.youtube_library === true} onChange={(event) => update({ youtube_library: event.target.checked })} /> Use my YouTube library for Custom Video backgrounds <small>Only your recorded Studio uploads are eligible; unavailable clips fall back to the normal library.</small></label>}
            {draft.podcast_mode && <>
              <div className="editor-wide" style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "12px" }} aria-label="Podcast Studio two-host stage preview">
                <div><Image src="/assets/avatars/user_host_avatar.jpg" alt="User host avatar" width={640} height={360} style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong>Host A</strong><small>LenxiQ host</small></div>
                <div><Image src="/assets/avatars/female_co_presenter.jpg" alt="Female co-presenter avatar" width={640} height={360} style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong>Host B</strong><small>Female co-presenter</small></div>
              </div>
              <label>Podcast source audio<StudioPicker required value={draft.podcast_source_key || ""} onChange={(value) => update({ podcast_source_key: value || undefined })} options={[{ value: "", label: "Choose uploaded podcast audio…" }, ...assets.filter((asset) => asset.folder === "podcasts").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Podcast source audio" /><small>MP3/WAV/M4A source; removed from R2 only after a completed render.</small></label>
              <label>Host A user presenter<StudioPicker value={draft.podcast_host_a_asset_key || "avatars/user_host_avatar.jpg"} onChange={(value) => update({ podcast_host_a_asset_key: value || "avatars/user_host_avatar.jpg" })} options={[{ value: "avatars/user_host_avatar.jpg", label: "LenxiQ user host" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/user_host_avatar.jpg").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host A user presenter" /></label>
              <label>Host B female presenter<StudioPicker value={draft.podcast_host_b_asset_key || "avatars/female_co_presenter.jpg"} onChange={(value) => update({ podcast_host_b_asset_key: value || "avatars/female_co_presenter.jpg" })} options={[{ value: "avatars/female_co_presenter.jpg", label: "Female co-presenter" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/female_co_presenter.jpg").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host B female presenter" /></label>
              <label>Cutaway mode<StudioPicker value={draft.podcast_cutaway_mode || "hosts_only"} onChange={(value) => update({ podcast_cutaway_mode: value as Draft["podcast_cutaway_mode"] })} options={[{ value: "hosts_only", label: "Hosts Only (default)" }, { value: "sparse_cutaways", label: "Sparse Cutaways" }]} ariaLabel="Cutaway mode" /><small>Cutaways use selected assets first, then return to the studio cameras.</small></label>
              <div className="control-grid editor-wide">
                <label>Host A name<input maxLength={80} value={draft.host_a_name || "Host A"} onChange={(event) => update({ host_a_name: event.target.value })} /></label>
                <label>Host B name<input maxLength={80} value={draft.host_b_name || "Host B"} onChange={(event) => update({ host_b_name: event.target.value })} /></label>
                <label>Speaker count<StudioPicker value={String(draft.speaker_count || 2)} onChange={(value) => update({ speaker_count: value === "1" ? 1 : 2 })} options={[{ value: "2", label: "Two speakers" }, { value: "1", label: "Solo host" }]} ariaLabel="Speaker count" /></label>
                <label>Studio theme<StudioPicker value={draft.studio_theme || "warm_studio"} onChange={(value) => update({ studio_theme: value as Draft["studio_theme"] })} options={[{ value: "warm_studio", label: "Warm Studio" }, { value: "obsidian_studio", label: "Obsidian Studio" }, { value: "daylight_loft", label: "Daylight Loft" }]} ariaLabel="Studio theme" /></label>
              </div>
              <details className="editor-wide"><summary>Advanced studio plates</summary><div className="control-grid">
                <label>Wide room plate<StudioPicker value={draft.studio_wide_asset_key || ""} onChange={(value) => update({ studio_wide_asset_key: value || undefined })} options={[{ value: "", label: "Generated cohesive room" }, ...assets.filter((asset) => /\.(png|jpe?g|webp|mp4|webm)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Wide room plate" /></label>
                <label>Host A talking loop<StudioPicker value={draft.host_a_talk_asset_key || ""} onChange={(value) => update({ host_a_talk_asset_key: value || undefined })} options={[{ value: "", label: "Use avatar" }, ...assets.filter((asset) => /\.(mp4|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host A talking loop" /></label>
                <label>Host B talking loop<StudioPicker value={draft.host_b_talk_asset_key || ""} onChange={(value) => update({ host_b_talk_asset_key: value || undefined })} options={[{ value: "", label: "Use avatar" }, ...assets.filter((asset) => /\.(mp4|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host B talking loop" /></label>
                <label className="checkbox"><input type="checkbox" checked={draft.show_waveform !== false} onChange={(event) => update({ show_waveform: event.target.checked })} /> Show compact waveform</label>
                <label className="checkbox"><input type="checkbox" checked={draft.show_captions === true} onChange={(event) => update({ show_captions: event.target.checked })} /> Show kinetic captions</label>
                <label className="checkbox"><input type="checkbox" checked={draft.listener_reactions !== false} onChange={(event) => update({ listener_reactions: event.target.checked })} /> Listener reactions</label>
                <label className="checkbox"><input type="checkbox" checked={draft.audio_mastering !== false} onChange={(event) => update({ audio_mastering: event.target.checked })} /> Broadcast audio mastering</label>
              </div></details>
            </>}
          </>}
        </fieldset>
        {!!draft.sources?.length && <details className="preview-sources">
          <summary>Research sources for the generated draft</summary>
          <ul>{draft.sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ul>
        </details>}
        {draft.custom_creation && <section className="scene-layout-panel"><div className="scene-pills">{template.scene_layouts.map((layout, index) => <button type="button" key={layout.key} className="scene-pill" onClick={() => document.getElementById(`scene-${index}`)?.scrollIntoView({ behavior: "smooth", block: "start" })}><strong>{layout.key}</strong><small>{layout.start}–{layout.end}s · {layout.display_type.replaceAll("_", " ")}</small></button>)}</div></section>}
        <fieldset disabled={working} className="editor-scenes">
          <legend>Narration and footage</legend>
          {draft.scenes.map((scene, index) => <section className="scene" key={index} aria-labelledby={`scene-${index}`}>
            <div className="scene-top">
              <h3 id={`scene-${index}`}>Scene {index + 1}</h3>
              <div className="scene-tools">
                <button type="button" className="icon-button" aria-label={`Move scene ${index + 1} up`} disabled={index === 0} onClick={() => moveScene(index, -1)}><ArrowUp size={17} /></button>
                <button type="button" className="icon-button" aria-label={`Move scene ${index + 1} down`} disabled={index === draft.scenes.length - 1} onClick={() => moveScene(index, 1)}><ArrowDown size={17} /></button>
                <button type="button" className="icon-button danger" aria-label={`Delete scene ${index + 1}`} onClick={() => updateScenes(draft.scenes.filter((_, i) => i !== index))}><Trash2 size={16} /></button>
              </div>
            </div>
            {scene.chapter_title && <label>Chapter title<input value={scene.chapter_title} maxLength={80}
              onChange={(event) => updateScene(index, { chapter_title: event.target.value })} /></label>}
            <label>Narration<textarea rows={3} required value={scene.narration} onChange={(event) => updateScene(index, { narration: event.target.value })} /></label>
            {scene.visual_notes !== undefined && <label>Visual directions <small>Not spoken aloud; review search terms below</small><textarea rows={2} value={scene.visual_notes} onChange={(event) => updateScene(index, { visual_notes: event.target.value })} /></label>}
            <label>Footage search terms <small>Separated by commas</small><input value={scene.search_queries.join(",")}
              onChange={(event) => updateScene(index, { search_queries: event.target.value.split(",") })} /></label>
            {draft.custom_creation && <div className="scene-layout-controls"><label>Display<StudioPicker value={template.scene_layouts[index]?.display_type || "fullscreen_clip"} onChange={(value) => { const layouts = [...template.scene_layouts]; layouts[index] = { ...(layouts[index] || DEFAULT_TEMPLATE.scene_layouts[0]), display_type: value as DisplayType }; update({ template: { ...template, scene_layouts: layouts } }); }} options={[{value:"zoom_punch",label:"Zoom punch"},{value:"fullscreen_clip",label:"Fullscreen clip"},{value:"text_callout_card",label:"Text callout card"}]} ariaLabel="Display type" /></label></div>}
            {draft.custom_creation && <div className="scene-custom-assets">
              <label>Scene source override<StudioPicker value={scene.source_override || ""} onChange={(value) => updateScene(index, { source_override: (value || undefined) as Scene["source_override"] })} options={[{ value: "", label: "Automatic source" }, { value: "custom_image", label: "Custom image (Ken Burns)" }, { value: "custom_clip", label: "Custom clip (loop/trim)" }, { value: "avatar_full", label: "Full-scene avatar" }, { value: "pixabay_fallback", label: "Pixabay fallback" }]} ariaLabel="Scene source override" /></label>
              {(scene.source_override === "custom_image" || scene.custom_image) && <label>R2 image<StudioPicker value={scene.custom_image || ""} onChange={(value) => updateScene(index, { custom_image: value || undefined })} options={[{ value: "", label: "Choose an image…" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="R2 image" /></label>}
              {(scene.source_override === "custom_clip" || scene.custom_clip) && <label>R2 clip<StudioPicker value={scene.custom_clip || ""} onChange={(value) => updateScene(index, { custom_clip: value || undefined })} options={[{ value: "", label: "Choose a clip…" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(mp4|mov|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="R2 clip" /></label>}
              <label className="checkbox"><input type="checkbox" checked={scene.pixabay_fallback === true} onChange={(event) => updateScene(index, { pixabay_fallback: event.target.checked })} /> Allow Pixabay if the custom source is unavailable</label>
            </div>}
            {!!scene.ai_beats?.length && <section className="ai-beats" aria-label={`AI visual beats for scene ${index + 1}`}><h4>AI storyboard beats <small>Tap a source to save credits</small></h4>{scene.ai_beats.map((beat) => <details className="ai-beat" key={beat.beat_index} open><summary><span>Beat {beat.beat_index + 1} · {beat.duration_sec}s</span><span className="source-badge">{sourceLabel[beat.source]}</span></summary><label>Visual prompt<textarea rows={2} value={beat.prompt} onChange={(event) => updateBeat(index, beat.beat_index, { prompt: event.target.value })} /></label><div className="beat-actions">{(["ai_t2v", "ai_i2v_chain", "pixabay", "ken_burns"] as AiBeatSource[]).map((source) => <button type="button" className="text-button" key={source} aria-pressed={beat.source === source} onClick={() => updateBeat(index, beat.beat_index, { source })}>{sourceLabel[source]}</button>)}</div></details>)}</section>}
          </section>)}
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
          <button className="button button-primary" disabled={working || !draft.scenes.length || (draft.podcast_mode === true && !draft.podcast_source_key)}>
            {busy === "save" ? <LoaderCircle className="spinner" size={17} /> : <Clapperboard size={17} />} {busy === "save" ? "Queuing…" : draft.podcast_mode ? "Save / Render Podcast" : "Approve & render"}
          </button>
        </div>
      </footer>
    </form>
  </Modal>;
}
