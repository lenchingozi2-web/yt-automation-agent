import { type ChangeEvent, type FormEvent, useRef, useState } from "react";
import { ArrowRight, Clapperboard, FileText, LoaderCircle, Monitor, Smartphone, Sparkles, WandSparkles } from "lucide-react";
import { durationFromBrief, type Draft } from "@/src/lib/studio";
import { parseFullScript } from "@/src/lib/studio-import";
import { MAX_AI_CINEMA_SECONDS, MAX_VIDEO_MINUTES } from "@/src/lib/studio-limits";
import { estimateModalVideo, MODAL_APP_HARD_CAP_USD, MODAL_SOFT_WARNING_USD } from "@/src/lib/studio-ai-budget";
import { DEFAULT_TEMPLATE, type ClipAudioMode, type CustomVideoTemplate, type FootageFillMode, validateTemplate } from "@/src/lib/custom-video-templates";

const DURATIONS = [[60, "1m"], [90, "90s"], [180, "3m"], [300, "5m"], [480, "8m"], [600, "10m"], [720, "12m"], [900, "15m"], [1200, "20m"], [1500, "25m"], [1800, "30m"], [0, "Custom"]] as const;

export function Composer({ id, busy, disabled, generate, edit, enrich, onWorkflowModeChange }: {
  id: string;
  busy: boolean;
  disabled: boolean;
  generate: (prompt: string, seconds: number, format: Draft["format"], review: boolean, requestId: string, customCreation: boolean, podcastMode: boolean, template?: CustomVideoTemplate, clipAudioMode?: ClipAudioMode, footageFillMode?: FootageFillMode, aiSettings?: { ai_cinema_mode: boolean; ai_video_tier: Draft["ai_video_tier"]; ai_strategy: Draft["ai_strategy"]; ai_style_bible: string; ai_fallback_on_cap: boolean; ai_include_presenter: boolean }) => Promise<boolean>;
  edit: (draft: Draft, notes?: string[]) => void;
  enrich: (draft: Draft, notes: string[]) => Promise<{draft: Draft; notes: string[]}>;
  onWorkflowModeChange?: (mode: "auto" | "cinema" | "custom" | "podcast") => void;
}) {
  const [mode, setMode] = useState<"generate" | "paste">("generate");
  const [format, setFormat] = useState<Draft["format"]>("16:9");
  const [formatChosen, setFormatChosen] = useState(false);
  const [pasteError, setPasteError] = useState("");
  const [importing, setImporting] = useState(false);
  const [duration, setDuration] = useState(180);
  const [durationChosen, setDurationChosen] = useState(false);
  const [custom, setCustom] = useState("3");
  const [prompt, setPrompt] = useState("");
  const [script, setScript] = useState("");
  const [review, setReview] = useState(false);
  const [workflowMode, setWorkflowMode] = useState<"auto" | "cinema" | "custom" | "podcast">("auto");
  const [template, setTemplate] = useState<CustomVideoTemplate>(DEFAULT_TEMPLATE);
  const [templates, setTemplates] = useState<CustomVideoTemplate[]>([DEFAULT_TEMPLATE]);
  const [clipAudioMode, setClipAudioMode] = useState<ClipAudioMode>(DEFAULT_TEMPLATE.clip_audio_mode);
  const [footageFillMode, setFootageFillMode] = useState<FootageFillMode>(DEFAULT_TEMPLATE.footage_fill_mode);
  const customCreation = workflowMode === "custom";
  const cinemaMode = workflowMode === "cinema";
  const podcastMode = workflowMode === "podcast";
  const [aiTier, setAiTier] = useState<NonNullable<Draft["ai_video_tier"]>>("eco_480p");
  const [aiStrategy, setAiStrategy] = useState<NonNullable<Draft["ai_strategy"]>>("hybrid");
  const [styleBible, setStyleBible] = useState("Documentary realism: natural light, grounded compositions, human detail, restrained camera movement.");
  const [fallbackOnCap, setFallbackOnCap] = useState(true);
  const [includePresenter, setIncludePresenter] = useState(false);
  function chooseWorkflow(next: "auto" | "cinema" | "custom" | "podcast") {
    setWorkflowMode(next);
    if (next === "cinema") { setDuration(Math.min(duration || 180, MAX_AI_CINEMA_SECONDS)); setDurationChosen(true); }
    onWorkflowModeChange?.(next);
  }
  const request = useRef<{ signature: string; id: string } | null>(null);
  function importTemplate(event: ChangeEvent<HTMLInputElement>) { const file = event.target.files?.[0]; if (!file) return; void file.text().then((text) => { const next = validateTemplate(JSON.parse(text)); setTemplates((current) => [next, ...current.filter((item) => item.name !== next.name)]); setTemplate(next); setClipAudioMode(next.clip_audio_mode); setFootageFillMode(next.footage_fill_mode); }).catch(() => setPasteError("That template JSON could not be imported.")); event.target.value = ""; }
  function exportTemplate() { const url = URL.createObjectURL(new Blob([JSON.stringify(template, null, 2)], { type: "application/json" })); const anchor = document.createElement("a"); anchor.href = url; anchor.download = template.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") + ".json"; anchor.click(); URL.revokeObjectURL(url); }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const seconds = mode === "generate" && !durationChosen ? durationFromBrief(prompt) ?? duration : duration || Math.round(Number(custom) * 60);
    if (mode === "paste") {
      if (importing) return;
      setImporting(true);
      try {
        const imported = parseFullScript(script, {
          format, formatChosen, durationSeconds: durationChosen ? seconds : undefined,
        });
        setPasteError("");
        // Explicit JSON drafts already contain creator-selected visual searches.
        if (script.trim().startsWith("{") || script.trim().startsWith("[")) edit({ ...imported.drafts[0], custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter }, imported.notes);
        else {
          try {
            const prepared = await enrich(imported.drafts[0], imported.notes);
            edit({ ...prepared.draft, custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter }, prepared.notes);
          } catch {
            edit({ ...imported.drafts[0], custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter }, [...imported.notes, "AI visual planning unavailable; review the contextual fallback searches."]);
          }
        }
      } catch (error) {
        setPasteError(error instanceof Error ? error.message : "Studio could not parse the pasted content.");
      } finally { setImporting(false); }
      return;
    }
    const safeSeconds = cinemaMode ? Math.min(seconds, MAX_AI_CINEMA_SECONDS) : seconds;
    const needsReview = review || customCreation || cinemaMode;
    const signature = JSON.stringify([prompt.trim(), safeSeconds, format, needsReview, customCreation, podcastMode, cinemaMode, template.name, clipAudioMode, footageFillMode, aiTier, aiStrategy, styleBible, fallbackOnCap, includePresenter]);
    if (request.current?.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    const current = request.current;
    void generate(prompt.trim(), safeSeconds, customCreation ? template.aspect_ratio : format, needsReview, current.id, customCreation, podcastMode, template, clipAudioMode, footageFillMode, { ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter }).then((completed) => {
      if (completed && request.current === current) request.current = null;
    });
  }

  return <section className="panel composer" id={id} aria-labelledby="compose-title">
    <div className="section-heading">
      <div className="section-icon"><Clapperboard size={21} /></div>
      <div><h2 id="compose-title">Create a video</h2><p>Start with a brief or paste an entire ready-made video script.</p></div>
    </div>
    <div className="mode-switch" role="group" aria-label="Script source">
      <button type="button" aria-pressed={mode === "generate"} onClick={() => setMode("generate")}><Sparkles size={16} /> Generate script</button>
      <button type="button" aria-pressed={mode === "paste"} onClick={() => setMode("paste")}><FileText size={16} /> Paste full content</button>
    </div>
    <fieldset className="creation-mode workflow-picker">
      <legend>Studio mode</legend>
      <div className="mode-switch" role="group" aria-label="Studio mode">
        {([["auto", "Auto Video", "Fast researched production with library visuals."], ["cinema", "AI Cinema", "Cinematic AI beats with a protected monthly budget."], ["custom", "Custom Video", "Use your clips, images, avatars, and audio."], ["podcast", "Podcast Studio", "Audio-first two-host episodes from an uploaded track."]] as const).map(([value, label, description]) => <button type="button" className="mode-card" key={value} aria-pressed={workflowMode === value} onClick={() => chooseWorkflow(value)}><strong>{value === "cinema" && <WandSparkles size={15} />}{label}</strong><small>{description}</small></button>)}
      </div>
      <p className="workflow-help">{workflowMode === "auto" ? "Brief or script with Pixabay media, narration, and Kokoro where available." : workflowMode === "cinema" ? "AI Cinema keeps narration protected while planning visual beats for review." : workflowMode === "custom" ? "Use your R2 clips, images, avatar placement, and audio-library tracks." : "Upload a podcast track for two inward-facing seated hosts, with speech-following dialogue motion. Hosts Only or Sparse Cutaways."}</p>
    </fieldset>
    {cinemaMode && <section className="cinema-controls" aria-label="AI Cinema controls">
      <div className="control-grid"><fieldset><legend>Visual tier</legend><div className="duration-chips">{([["eco_480p", "Eco 480p"], ["hd_720p", "Cinema 720p"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={aiTier === value} onClick={() => setAiTier(value)}>{label}</button>)}</div></fieldset>
      <fieldset><legend>AI strategy</legend><div className="duration-chips">{([["hook_only", "Hook Only"], ["hybrid", "Smart Hybrid"], ["full_cinema", "Full Cinema"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={aiStrategy === value} onClick={() => setAiStrategy(value)}>{label}</button>)}</div></fieldset></div>
      <label>Style Bible <small>Editable visual direction</small><textarea rows={3} value={styleBible} onChange={(event) => setStyleBible(event.target.value)} /></label>
      <div className="style-presets">{["Documentary Realism", "Neo-Noir Drama", "Clean Tech Explainer", "Warm Historical"].map((preset) => <button type="button" key={preset} className="text-button" onClick={() => setStyleBible(preset + ": consistent palette, deliberate framing, coherent visual motifs.")}>{preset}</button>)}</div>
      <label className="checkbox"><input type="checkbox" checked={fallbackOnCap} onChange={(event) => setFallbackOnCap(event.target.checked)} /> Fallback to Pixabay if the $26.50 cap is reached</label>
      <label className="checkbox"><input type="checkbox" checked={includePresenter} onChange={(event) => setIncludePresenter(event.target.checked)} /> Include presenter <small>Off by default</small></label>
    </section>}
    {workflowMode === "custom" && <>
      <div className="template-strip"><div><span className="eyebrow">Template</span><strong>{template.name}</strong><small>{template.aspect_ratio} · {template.scene_layouts.length} scene layouts</small></div><select aria-label="Template" value={template.name} onChange={(event) => { const next = templates.find((item) => item.name === event.target.value) || DEFAULT_TEMPLATE; setTemplate(next); setClipAudioMode(next.clip_audio_mode); setFootageFillMode(next.footage_fill_mode); }}>{templates.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select><label className="template-file button button-secondary">Import<input type="file" accept="application/json,.json" onChange={importTemplate} /></label><button type="button" className="button button-quiet" onClick={exportTemplate}>Export</button></div>
      <fieldset className="audio-mode-picker"><legend>Clip audio mode</legend><div className="duration-chips" role="group" aria-label="Clip audio mode">{([["keep_native", "Keep Native"], ["replace_tts", "Replace with AI Voice"], ["hybrid", "Hybrid"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={clipAudioMode === value} onClick={() => setClipAudioMode(value)}>{label}</button>)}</div><small>{clipAudioMode === "keep_native" ? "Use native clip audio when it exists." : clipAudioMode === "replace_tts" ? "Strip clip audio and use AI voice." : "Blend native audio with AI voice using short crossfades."}</small></fieldset>
      <fieldset className="audio-mode-picker"><legend>Pixabay footage</legend><div className="duration-chips" role="group" aria-label="Pixabay footage fill mode">{([["custom_only", "Custom only"], ["auto_fill_shortage", "Fill shortage"], ["augment_scenes", "Augment cutaways"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={footageFillMode === value} onClick={() => setFootageFillMode(value)}>{label}</button>)}</div><small>Uploaded assets are assigned in order. Custom only reuses them if scenes outnumber uploads; other modes let Pixabay fill gaps. {prompt.trim() ? `B-roll hint: ${prompt.trim().replace(/\s+/g, " ").slice(0, 90)}` : ""}</small></fieldset>
    </>}
    <form onSubmit={submit}>
      <label>{mode === "generate" ? (podcastMode ? "Podcast title or topic" : "Video brief") : "Your full video content — paste everything once"}
        {mode === "generate"
          ? <textarea value={prompt} onChange={(event) => setPrompt(event.target.value)} minLength={3} maxLength={4000} required
              placeholder="Explain how medical students can use active recall. Include a practical example." />
          : <textarea value={script} onChange={(event) => setScript(event.target.value)} required
              placeholder={"Title: My YouTube tutorial\nDuration: 20 minutes\nFormat: 16:9\nThumbnail: Build Your AI Engine\n\n## Scene 1 — Opening\nNarration:\nImagine making videos automatically...\nVisuals:\nA phone displaying a production dashboard\n\n## Scene 2 — How it works\nNarration:\nFirst, create a GitHub repository..."} rows={12} />}
      </label>
      {mode === "paste" && <p className="text-sm text-[var(--muted)]">One paste imports the title, narration, scenes, visual cues, description, tags, thumbnail text and duration. Up to 30 minutes of narration stays in ONE video with all scenes preserved. Your work is never published automatically.</p>}
      {mode === "paste" && pasteError && <p className="queue-warning" role="alert">{pasteError}</p>}
      <div className="composer-settings">
        {(workflowMode !== "custom" || mode === "paste") && <fieldset>
          <legend>Format</legend>
          <div className="format-switch">
            <button type="button" aria-pressed={format === "16:9"} onClick={() => { setFormat("16:9"); setFormatChosen(true); }}><Monitor size={17} /> Landscape <small>16:9</small></button>
            <button type="button" aria-pressed={format === "9:16"} onClick={() => { setFormat("9:16"); setFormatChosen(true); }}><Smartphone size={17} /> Portrait <small>9:16</small></button>
          </div>
        </fieldset>}
        {!podcastMode && <fieldset className="duration-picker"><legend>Approximate duration <small>{cinemaMode ? "1–10 min" : "up to 30 min"}</small></legend><div className="duration-chips" role="group" aria-label="Approximate duration">
          {DURATIONS.filter(([value]) => !cinemaMode || (value > 0 && value <= MAX_AI_CINEMA_SECONDS)).map(([value, label]) => <button type="button" key={value} aria-pressed={duration === value} onClick={() => { setDurationChosen(true); setDuration(value); }}>{label}</button>)}
        </div></fieldset>}
        {podcastMode ? <p className="workflow-help">Audio-driven · source length · no duration cap</p> : duration === 0 && <label>Minutes<input type="number" min="1" max={MAX_VIDEO_MINUTES} step="any" value={custom} onChange={(event) => setCustom(event.target.value)} required /></label>}
      </div>
      {mode === "generate" && !durationChosen && durationFromBrief(prompt) && durationFromBrief(prompt) !== duration &&
        <p className="text-sm text-[var(--muted)]">Using the duration in your brief. You can override it above.</p>}
      <div className="composer-footer">
        {mode === "generate"
          ? <label className="checkbox"><input type="checkbox" checked={review} onChange={(event) => setReview(event.target.checked)} /> Review the script before rendering</label>
          : <button type="button" className="text-button" disabled={disabled} onClick={() => edit({
              title: "New production", description: "", tags: [], format,
              duration_seconds: duration || Math.round(Number(custom) * 60) || 180,
              custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, avatar_mode: "off", template, template_id: template.id, clip_audio_mode: clipAudioMode, footage_fill_mode: footageFillMode, scenes: [{ scene_number: 1, narration: "", search_queries: ["cinematic b-roll"] }],
            })}>Start with a blank scene</button>}
        <button className="button button-primary" disabled={disabled || importing || (mode === "generate" ? prompt.trim().length < 3 : !script.trim())}>
          {importing ? "Preparing metadata and footage…" : busy ? "Generating script…" : mode === "paste" ? "Parse & review all scenes" : workflowMode === "podcast" ? "Prepare Podcast Studio" : workflowMode === "custom" ? "Create Custom Video" : workflowMode === "cinema" ? "Queue AI Cinema" : review ? "Generate script" : "Create Auto Video"}
          {busy || importing ? <LoaderCircle className="spinner" size={17} /> : <ArrowRight size={17} />}
        </button>
      </div>
      {cinemaMode && (() => { const estimate = estimateModalVideo({ durationMinutes: Math.max(1, Math.ceil((duration || 180) / 60)), quality: aiTier, mode: aiStrategy, format }); const remaining = Math.max(0, MODAL_APP_HARD_CAP_USD - estimate.reserved_usd); return <div className={"sticky-action-bar" + (estimate.reserved_usd >= MODAL_SOFT_WARNING_USD ? " is-warning" : "")}><span><strong>Est. ~${estimate.estimated_usd.toFixed(2)}</strong> · ${remaining.toFixed(2)} left{estimate.reserved_usd >= MODAL_SOFT_WARNING_USD && <small> Near the safe cap</small>}</span><button className="button button-primary" type="submit" disabled={disabled || busy}>{busy ? "Queueing…" : "Generate / Queue"}</button></div>; })()}
    </form>
  </section>;
}
