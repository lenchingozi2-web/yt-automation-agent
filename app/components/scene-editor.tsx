import { ArrowDown, ArrowUp, Clapperboard, LoaderCircle, Plus, RefreshCw, Trash2, X } from "lucide-react";
import type { Draft, Scene } from "@/src/lib/studio";
import { MAX_VIDEO_SECONDS, MAX_VIDEO_SCENES } from "@/src/lib/studio-limits";
import { Modal, Notice, type Feedback } from "./studio-shell";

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
          <label>Format<select value={draft.format} onChange={(event) => update({ format: event.target.value as Draft["format"] })}>
            <option value="16:9">Landscape (16:9)</option><option value="9:16">Portrait (9:16)</option></select></label>
          <label>Target duration (seconds)<input type="number" min={60} max={MAX_VIDEO_SECONDS} required value={draft.duration_seconds || ""} onChange={(event) => update({ duration_seconds: Number(event.target.value) })} /></label>
          <label className="editor-wide">Description<textarea rows={3} maxLength={5000} value={draft.description} onChange={(event) => update({ description: event.target.value })} /></label>
          <label className="editor-wide">Thumbnail headline<input maxLength={90} value={draft.thumbnail_title ?? ""} placeholder={draft.title}
            onChange={(event) => update({ thumbnail_title: event.target.value })} /></label>
          <label className="editor-wide">Tags <small>Separated by commas</small><input value={draft.tags.join(",")}
            onChange={(event) => update({ tags: event.target.value.split(",") })} /></label>
          {draft.custom_creation && <>
            <label>Reusable avatar<select value={draft.avatar_mode || "off"} onChange={(event) => update({ avatar_mode: event.target.value as Draft["avatar_mode"] })}><option value="off">Off</option><option value="pip">PiP</option><option value="full-scene">Full-Scene</option></select></label>
            <label>Reusable avatar asset<select value={draft.avatar_asset_key || ""} onChange={(event) => update({ avatar_asset_key: event.target.value || undefined })}><option value="">Use generated presenter when needed</option>{assets.filter((asset) => asset.folder === "avatars").map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select></label>
            <label>Audio library track<select value={draft.audio_track_key || ""} onChange={(event) => update({ audio_track_key: event.target.value || undefined })}><option value="">No background track</option>{assets.filter((asset) => asset.folder === "audio-library").map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select><small>Pixabay fallback is available for scene visuals.</small></label>
            {draft.podcast_mode && <>
              <label>Podcast source audio<select required value={draft.podcast_source_key || ""} onChange={(event) => update({ podcast_source_key: event.target.value || undefined })}><option value="">Choose uploaded podcast audio…</option>{assets.filter((asset) => asset.folder === "podcasts").map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select><small>MP3/WAV/M4A source; removed from R2 only after a completed render.</small></label>
              <label>Host B female presenter<select value={draft.podcast_host_b_asset_key || ""} onChange={(event) => update({ podcast_host_b_asset_key: event.target.value || undefined })}><option value="">Default LenxiQ female co-host</option>{assets.filter((asset) => asset.folder === "avatars").map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select></label>
              <label>Cutaway mode<select value={draft.podcast_cutaway_mode || "hosts_only"} onChange={(event) => update({ podcast_cutaway_mode: event.target.value as Draft["podcast_cutaway_mode"] })}><option value="hosts_only">Hosts only (default)</option><option value="sparse_cutaways">Sparse marked cutaways</option></select><small>Cutaways use explicitly selected custom clips, then return to the hosts.</small></label>
            </>}
          </>}
        </fieldset>
        {!!draft.sources?.length && <details className="preview-sources">
          <summary>Research sources for the generated draft</summary>
          <ul>{draft.sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ul>
        </details>}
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
            {draft.custom_creation && <div className="scene-custom-assets">
              <label>Scene source override<select value={scene.source_override || ""} onChange={(event) => updateScene(index, { source_override: (event.target.value || undefined) as Scene["source_override"] })}>
                <option value="">Automatic source</option><option value="custom_image">Custom image (Ken Burns)</option><option value="custom_clip">Custom clip (loop/trim)</option><option value="avatar_full">Full-scene avatar</option><option value="pixabay_fallback">Pixabay fallback</option>
              </select></label>
              {(scene.source_override === "custom_image" || scene.custom_image) && <label>R2 image<select value={scene.custom_image || ""} onChange={(event) => updateScene(index, { custom_image: event.target.value || undefined })}><option value="">Choose an image…</option>{assets.filter((asset) => asset.folder === "custom-clips" && /\.(png|jpe?g|webp)$/i.test(asset.file_key)).map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select></label>}
              {(scene.source_override === "custom_clip" || scene.custom_clip) && <label>R2 clip<select value={scene.custom_clip || ""} onChange={(event) => updateScene(index, { custom_clip: event.target.value || undefined })}><option value="">Choose a clip…</option>{assets.filter((asset) => asset.folder === "custom-clips" && /\.(mp4|mov|webm|m4v)$/i.test(asset.file_key)).map((asset) => <option key={asset.file_key} value={asset.file_key}>{asset.display_name}</option>)}</select></label>}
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
          <button type="button" className="button button-secondary" disabled={working} onClick={regenerate}>
            {busy === "regenerate" ? <LoaderCircle className="spinner" size={17} /> : <RefreshCw size={17} />} Regenerate script
          </button>
          <button className="button button-primary" disabled={working || !draft.scenes.length || (draft.podcast_mode === true && !draft.podcast_source_key)}>
            {busy === "save" ? <LoaderCircle className="spinner" size={17} /> : <Clapperboard size={17} />} {busy === "save" ? "Queuing…" : "Approve & render"}
          </button>
        </div>
      </footer>
    </form>
  </Modal>;
}
