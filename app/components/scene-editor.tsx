import { ArrowDown, ArrowUp, Clapperboard, LoaderCircle, Plus, RefreshCw, Trash2, X } from "lucide-react";
import type { Draft, Scene } from "@/src/lib/studio";
import { MAX_VIDEO_SECONDS, MAX_VIDEO_SCENES } from "@/src/lib/studio-limits";
import { Modal, Notice, type Feedback } from "./studio-shell";
import { StudioPicker } from "./studio-picker";
import { DEFAULT_TEMPLATE, type DisplayType, type Motion, type TransitionIn } from "@/src/lib/custom-video-templates";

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
            <label>Audio library track<StudioPicker value={draft.audio_track_key || ""} onChange={(value) => update({ audio_track_key: value || undefined })} options={[{ value: "", label: "No background track" }, ...assets.filter((asset) => asset.folder === "audio-library").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Audio library track" /><small>Pixabay fallback is available for scene visuals.</small></label>
            {!draft.podcast_mode && <label className="checkbox editor-wide"><input type="checkbox" checked={draft.youtube_library === true} onChange={(event) => update({ youtube_library: event.target.checked })} /> Use my YouTube library for Custom Video backgrounds <small>Only your recorded Studio uploads are eligible; unavailable clips fall back to the normal library.</small></label>}
            {draft.podcast_mode && <>
              <div className="editor-wide" style={{ display: "grid", gridTemplateColumns: "repeat(2, minmax(0, 1fr))", gap: "12px" }} aria-label="Podcast Studio two-host stage preview">
                <div><img src="/assets/avatars/user_host_avatar.jpg" alt="User host avatar" style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong>Host A</strong><small>LenxiQ host</small></div>
                <div><img src="/assets/avatars/female_co_presenter.jpg" alt="Female co-presenter avatar" style={{ width: "100%", aspectRatio: "16 / 9", objectFit: "cover", borderRadius: "12px" }} /><strong>Host B</strong><small>Female co-presenter</small></div>
              </div>
              <label>Podcast source audio<StudioPicker required value={draft.podcast_source_key || ""} onChange={(value) => update({ podcast_source_key: value || undefined })} options={[{ value: "", label: "Choose uploaded podcast audio…" }, ...assets.filter((asset) => asset.folder === "podcasts").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Podcast source audio" /><small>MP3/WAV/M4A source; removed from R2 only after a completed render.</small></label>
              <label>Host A user presenter<StudioPicker value={draft.podcast_host_a_asset_key || "avatars/user_host_avatar.jpg"} onChange={(value) => update({ podcast_host_a_asset_key: value || "avatars/user_host_avatar.jpg" })} options={[{ value: "avatars/user_host_avatar.jpg", label: "LenxiQ user host" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/user_host_avatar.jpg").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host A user presenter" /></label>
              <label>Host B female presenter<StudioPicker value={draft.podcast_host_b_asset_key || "avatars/female_co_presenter.jpg"} onChange={(value) => update({ podcast_host_b_asset_key: value || "avatars/female_co_presenter.jpg" })} options={[{ value: "avatars/female_co_presenter.jpg", label: "Female co-presenter" }, ...assets.filter((asset) => asset.folder === "avatars" && asset.file_key !== "avatars/female_co_presenter.jpg").map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="Host B female presenter" /></label>
              <label>Cutaway mode<StudioPicker value={draft.podcast_cutaway_mode || "hosts_only"} onChange={(value) => update({ podcast_cutaway_mode: value as Draft["podcast_cutaway_mode"] })} options={[{ value: "hosts_only", label: "Hosts Only (default)" }, { value: "sparse_cutaways", label: "Sparse Cutaways" }]} ariaLabel="Cutaway mode" /><small>Cutaways use explicitly selected custom clips, then return to the hosts.</small></label>
            </>}
          </>}
        </fieldset>
        {!!draft.sources?.length && <details className="preview-sources">
          <summary>Research sources for the generated draft</summary>
          <ul>{draft.sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ul>
        </details>}
        {draft.custom_creation && <section className="scene-layout-panel"><div className="scene-pills">{template.scene_layouts.map((layout, index) => <button type="button" key={layout.key} className="scene-pill" onClick={() => document.getElementById(`scene-${index}`)?.scrollIntoView({ behavior: "smooth", block: "start" })}><strong>{layout.key}</strong><small>{layout.start}–{layout.end}s · {layout.display_type.replaceAll("_", " ")}</small></button>)}</div><button type="button" className="text-button" onClick={() => { const url = URL.createObjectURL(new Blob([JSON.stringify(template, null, 2)], { type: "application/json" })); const anchor = document.createElement("a"); anchor.href = url; anchor.download = template.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") + ".json"; anchor.click(); URL.revokeObjectURL(url); }}>Save as Template</button></section>}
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
            {draft.custom_creation && <div className="scene-layout-controls"><label>Display<StudioPicker value={template.scene_layouts[index]?.display_type || "fullscreen_clip"} onChange={(value) => { const layouts = [...template.scene_layouts]; layouts[index] = { ...(layouts[index] || DEFAULT_TEMPLATE.scene_layouts[0]), display_type: value as DisplayType }; update({ template: { ...template, scene_layouts: layouts } }); }} options={[{value:"zoom_punch",label:"Zoom punch"},{value:"fullscreen_clip",label:"Fullscreen clip"},{value:"clip_with_pip",label:"Clip + PiP"},{value:"text_callout_card",label:"Text callout card"}]} ariaLabel="Display type" /></label><label>Motion<StudioPicker value={template.scene_layouts[index]?.motion || "none"} onChange={(value) => { const layouts = [...template.scene_layouts]; layouts[index] = { ...(layouts[index] || DEFAULT_TEMPLATE.scene_layouts[0]), motion: value as Motion }; update({ template: { ...template, scene_layouts: layouts } }); }} options={[{value:"none",label:"None"},{value:"slow_zoom_in",label:"Slow zoom in"}]} ariaLabel="Motion" /></label><label>Transition<StudioPicker value={template.scene_layouts[index]?.transition_in || "cut"} onChange={(value) => { const layouts = [...template.scene_layouts]; layouts[index] = { ...(layouts[index] || DEFAULT_TEMPLATE.scene_layouts[0]), transition_in: value as TransitionIn }; update({ template: { ...template, scene_layouts: layouts } }); }} options={[{value:"cut",label:"Cut"},{value:"slide_left",label:"Slide left"},{value:"crossfade",label:"Crossfade"},{value:"zoom",label:"Zoom"}]} ariaLabel="Transition" /></label></div>}
            {draft.custom_creation && <div className="scene-custom-assets">
              <label>Scene source override<StudioPicker value={scene.source_override || ""} onChange={(value) => updateScene(index, { source_override: (value || undefined) as Scene["source_override"] })} options={[{ value: "", label: "Automatic source" }, { value: "custom_image", label: "Custom image (Ken Burns)" }, { value: "custom_clip", label: "Custom clip (loop/trim)" }, { value: "avatar_full", label: "Full-scene avatar" }, { value: "pixabay_fallback", label: "Pixabay fallback" }]} ariaLabel="Scene source override" /></label>
              {(scene.source_override === "custom_image" || scene.custom_image) && <label>R2 image<StudioPicker value={scene.custom_image || ""} onChange={(value) => updateScene(index, { custom_image: value || undefined })} options={[{ value: "", label: "Choose an image…" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="R2 image" /></label>}
              {(scene.source_override === "custom_clip" || scene.custom_clip) && <label>R2 clip<StudioPicker value={scene.custom_clip || ""} onChange={(value) => updateScene(index, { custom_clip: value || undefined })} options={[{ value: "", label: "Choose a clip…" }, ...assets.filter((asset) => asset.folder === "custom-clips" && /\.(mp4|mov|webm|m4v)$/i.test(asset.file_key)).map((asset) => ({ value: asset.file_key, label: asset.display_name }))]} ariaLabel="R2 clip" /></label>}
              <label className="checkbox"><input type="checkbox" checked={scene.pixabay_fallback === true} onChange={(event) => updateScene(index, { pixabay_fallback: event.target.checked })} /> Allow Pixabay if the custom source is unavailable</label>
            </div>}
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
