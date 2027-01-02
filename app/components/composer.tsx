import { type ChangeEvent, type FormEvent, useRef, useState } from "react";
import { ArrowRight, CheckCircle2, Clapperboard, FileText, Layers, LoaderCircle, Mic, Monitor, Smartphone, Sparkles, WandSparkles, Zap } from "lucide-react";
import {
  DEFAULT_HOST_A_VOICE,
  DEFAULT_HOST_B_VOICE,
  KOKORO_FEMALE_VOICES,
  KOKORO_MALE_VOICES,
  durationFromBrief,
  type CustomFillMode,
  type Draft,
  type PodcastCutawayMode,
  type PodcastDisplayMode,
  type ThumbnailMode,
} from "@/src/lib/studio";
import { parseFullScript } from "@/src/lib/studio-import";
import { MAX_AI_CINEMA_SECONDS, MAX_VIDEO_MINUTES } from "@/src/lib/studio-limits";
import { estimateModalVideo, estimateMuseTalkLipSync, estimatePodcastSpeakingSeconds, MODAL_APP_HARD_CAP_USD, MODAL_SOFT_WARNING_USD } from "@/src/lib/studio-ai-budget";
import { DEFAULT_TEMPLATE, type ClipAudioMode, type CustomVideoTemplate, type FootageFillMode, validateTemplate } from "@/src/lib/custom-video-templates";
import { normalizeCustomFillMode, toLegacyFootageFillMode } from "@/src/lib/studio-custom-match";

const DURATIONS = [[30, "30s"], [60, "1m"], [90, "90s"], [180, "3m"], [300, "5m"], [480, "8m"], [600, "10m"], [720, "12m"], [900, "15m"], [1200, "20m"], [1500, "25m"], [1800, "30m"], [0, "Custom"]] as const;

export type ComposerPodcastSettings = {
  host_a_voice: string;
  host_b_voice: string;
  podcast_cutaway_mode: PodcastCutawayMode;
  podcast_display_mode: PodcastDisplayMode;
  podcast_script_mode: "dual_kokoro" | "uploaded_audio";
  lipsync_enabled: boolean;
};

export function Composer({ id, busy, disabled, generate, edit, enrich, onWorkflowModeChange, onOpenPodcastVault, verifiedPodcastAssetsCount }: {
  id: string;
  busy: boolean;
  disabled: boolean;
  generate: (prompt: string, seconds: number, format: Draft["format"], review: boolean, requestId: string, customCreation: boolean, podcastMode: boolean, template?: CustomVideoTemplate, clipAudioMode?: ClipAudioMode, footageFillMode?: FootageFillMode, aiSettings?: { ai_cinema_mode: boolean; ai_video_tier: Draft["ai_video_tier"]; ai_strategy: Draft["ai_strategy"]; ai_style_bible: string; ai_fallback_on_cap: boolean; ai_include_presenter: boolean; ai_lipsync_enabled: boolean }, customFillMode?: CustomFillMode, thumbnailMode?: ThumbnailMode, podcastSettings?: ComposerPodcastSettings) => Promise<boolean>;
  edit: (draft: Draft, notes?: string[]) => void;
  enrich: (draft: Draft, notes: string[]) => Promise<{draft: Draft; notes: string[]}>;
  onWorkflowModeChange?: (mode: "auto" | "cinema" | "custom" | "podcast") => void;
  onOpenPodcastVault?: () => void;
  verifiedPodcastAssetsCount?: number | null;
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
  const [customFillMode, setCustomFillMode] = useState<CustomFillMode>("smart_pixabay");
  const [thumbnailMode, setThumbnailMode] = useState<ThumbnailMode>("brand");
  const footageFillMode: FootageFillMode = toLegacyFootageFillMode(customFillMode);
  const customCreation = workflowMode === "custom";
  const cinemaMode = workflowMode === "cinema";
  const podcastMode = workflowMode === "podcast";
  const [aiTier, setAiTier] = useState<NonNullable<Draft["ai_video_tier"]>>("eco_480p");
  const [aiStrategy, setAiStrategy] = useState<NonNullable<Draft["ai_strategy"]>>("full_cinema");
  const [styleBible, setStyleBible] = useState("Cinematic 35mm film realism: razor-sharp optical focus, motivated volumetric lighting, deep rich shadows, cohesive natural color grading, physically grounded camera motion, and literal visual fidelity to the spoken story world.");
  const [fallbackOnCap, setFallbackOnCap] = useState(true);
  const [includePresenter, setIncludePresenter] = useState(false);
  const [aiLipsyncEnabled, setAiLipsyncEnabled] = useState(false);
  const [hostAVoice, setHostAVoice] = useState<string>(DEFAULT_HOST_A_VOICE);
  const [hostBVoice, setHostBVoice] = useState<string>(DEFAULT_HOST_B_VOICE);
  const [podcastCutawayMode, setPodcastCutawayMode] = useState<PodcastCutawayMode>("verified_and_pixabay");
  const [podcastDisplayMode, setPodcastDisplayMode] = useState<PodcastDisplayMode>("showcase_panel");
  const [podcastLipsyncEnabled, setPodcastLipsyncEnabled] = useState<boolean>(true);
  function chooseWorkflow(next: "auto" | "cinema" | "custom" | "podcast") {
    setWorkflowMode(next);
    if (next === "cinema") { setDuration(Math.min(duration || 180, MAX_AI_CINEMA_SECONDS)); setDurationChosen(true); }
    if (next === "podcast") { setFormat("16:9"); setFormatChosen(false); }
    onWorkflowModeChange?.(next);
  }
  function chooseScriptSource(next: "generate" | "paste") {
    setMode(next);
    if (workflowMode === "podcast" && !formatChosen) {
      setFormat("16:9");
    }
  }
  const request = useRef<{ signature: string; id: string } | null>(null);
  function importTemplate(event: ChangeEvent<HTMLInputElement>) { const file = event.target.files?.[0]; if (!file) return; void file.text().then((text) => { const next = validateTemplate(JSON.parse(text)); setTemplates((current) => [next, ...current.filter((item) => item.name !== next.name)]); setTemplate(next); setClipAudioMode(next.clip_audio_mode); setCustomFillMode(normalizeCustomFillMode(undefined, next.footage_fill_mode)); }).catch(() => setPasteError("That template JSON could not be imported.")); event.target.value = ""; }
  function exportTemplate() { const url = URL.createObjectURL(new Blob([JSON.stringify(template, null, 2)], { type: "application/json" })); const anchor = document.createElement("a"); anchor.href = url; anchor.download = template.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") + ".json"; anchor.click(); URL.revokeObjectURL(url); }

  const activePodcastSettings: ComposerPodcastSettings = {
    host_a_voice: hostAVoice,
    host_b_voice: hostBVoice,
    podcast_cutaway_mode: podcastCutawayMode,
    podcast_display_mode: podcastDisplayMode,
    podcast_script_mode: "dual_kokoro",
    lipsync_enabled: podcastLipsyncEnabled,
  };

  const podcastCutawayShort = podcastCutawayMode === "verified_and_pixabay" ? "Verified Assets + Pixabay" : podcastCutawayMode === "verified_only" ? "Verified Assets Only" : "Studio Only";
  const podcastDisplayShort = podcastDisplayMode === "showcase_panel" ? "Showcase" : podcastDisplayMode === "popup_callout" ? "Pop-Up" : "Detail PiP";
  const podcastSourceText = mode === "paste" ? script : prompt;
  const podcastSpeakingSeconds = estimatePodcastSpeakingSeconds(podcastSourceText, 3);
  const podcastVisibleRatio = podcastCutawayMode === "hosts_only" ? 0.9 : podcastDisplayMode === "detail_pip" ? 0.85 : 0.82;
  const podcastLipsyncEst = estimateMuseTalkLipSync({
    speakingSeconds: podcastSpeakingSeconds,
    visibleHostRatio: podcastVisibleRatio,
    gpuType: "L4",
  });

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const seconds = mode === "generate" && !durationChosen ? durationFromBrief(prompt) ?? duration : duration || Math.round(Number(custom) * 60);
    const resolvedFormat: Draft["format"] = podcastMode && !formatChosen ? "16:9" : format;
    if (mode === "paste") {
      if (importing) return;
      setImporting(true);
      try {
        const imported = parseFullScript(script, {
          format: resolvedFormat, formatChosen, durationSeconds: durationChosen ? seconds : undefined, aiCinemaMode: cinemaMode,
        });
        setPasteError("");
        const importedFormat: Draft["format"] = podcastMode && !formatChosen && imported.drafts[0].format !== "9:16"
          ? "16:9"
          : imported.drafts[0].format;
        // Explicit JSON drafts already contain creator-selected visual searches.
        const customFields = customCreation ? { template, template_id: template.id, clip_audio_mode: clipAudioMode, footage_fill_mode: footageFillMode, custom_fill_mode: customFillMode } : {};
        const podcastFields = podcastMode ? { ...activePodcastSettings, show_captions: true } : {};
        const commonFields = { ...customFields, ...podcastFields, thumbnail_mode: thumbnailMode, custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter, ai_lipsync_enabled: cinemaMode && aiLipsyncEnabled };
        if (script.trim().startsWith("{") || script.trim().startsWith("[")) edit({ ...imported.drafts[0], ...commonFields, format: importedFormat }, imported.notes);
        else {
          try {
            const prepared = await enrich({ ...imported.drafts[0], ...commonFields, format: importedFormat }, imported.notes);
            edit({ ...commonFields, ...prepared.draft, format: importedFormat, thumbnail_mode: thumbnailMode }, prepared.notes);
          } catch {
            edit({ ...imported.drafts[0], ...commonFields, format: importedFormat }, [...imported.notes, "AI visual planning unavailable; review the contextual fallback searches."]);
          }
        }
      } catch (error) {
        setPasteError(error instanceof Error ? error.message : "Studio could not parse the pasted content.");
      } finally { setImporting(false); }
      return;
    }
    const safeSeconds = cinemaMode ? Math.min(seconds, MAX_AI_CINEMA_SECONDS) : seconds;
    const needsReview = review || customCreation || cinemaMode || podcastMode;
    const submitFormat: Draft["format"] = customCreation ? template.aspect_ratio : resolvedFormat;
    const signature = JSON.stringify([prompt.trim(), safeSeconds, submitFormat, needsReview, customCreation, podcastMode, cinemaMode, customCreation ? template.name : "", customCreation ? clipAudioMode : "", customCreation ? customFillMode : "", aiTier, aiStrategy, styleBible, fallbackOnCap, includePresenter, aiLipsyncEnabled, thumbnailMode, podcastMode ? activePodcastSettings : null]);
    if (request.current?.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    const current = request.current;
    void generate(
      prompt.trim(),
      safeSeconds,
      submitFormat,
      needsReview,
      current.id,
      customCreation,
      podcastMode,
      customCreation ? template : undefined,
      customCreation ? clipAudioMode : undefined,
      customCreation ? footageFillMode : undefined,
      { ai_cinema_mode: cinemaMode, ai_video_tier: aiTier, ai_strategy: aiStrategy, ai_style_bible: styleBible, ai_fallback_on_cap: fallbackOnCap, ai_include_presenter: includePresenter, ai_lipsync_enabled: cinemaMode && aiLipsyncEnabled },
      customCreation ? customFillMode : undefined,
      thumbnailMode,
      podcastMode ? activePodcastSettings : undefined,
    ).then((completed) => {
      if (completed && request.current === current) request.current = null;
    });
  }

  return <section className="panel composer" id={id} aria-labelledby="compose-title">
    <div className="section-heading">
      <div className="section-icon"><Clapperboard size={21} /></div>
      <div><h2 id="compose-title">Create a video</h2></div>
    </div>
    <div className="mode-switch" role="group" aria-label="Script source">
      <button type="button" aria-pressed={mode === "generate"} onClick={() => chooseScriptSource("generate")}><Sparkles size={16} /> Generate script</button>
      <button type="button" aria-pressed={mode === "paste"} onClick={() => chooseScriptSource("paste")}><FileText size={16} /> Paste full content</button>
    </div>
    <fieldset className="creation-mode workflow-picker">
      <legend>Studio mode</legend>
      <div className="mode-switch" role="group" aria-label="Studio mode">
        {([["auto", "Auto Video", Zap], ["cinema", "AI Cinema", WandSparkles], ["custom", "Custom Video", Layers], ["podcast", "Podcast", Mic]] as const).map(([value, label, Icon]) => <button type="button" className="mode-card" key={value} aria-pressed={workflowMode === value} onClick={() => chooseWorkflow(value)}><Icon size={15} aria-hidden="true" /><span>{label}</span></button>)}
      </div>
    </fieldset>
    {cinemaMode && <section className="cinema-controls" aria-label="AI Cinema controls">
      <div className="control-grid"><fieldset><legend>Visual tier</legend><div className="duration-chips">{([["eco_480p", "Eco 720p"], ["balanced", "Balanced 720p"], ["hd_720p", "Cinema 720p"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={aiTier === value} onClick={() => setAiTier(value)}>{label}</button>)}</div></fieldset>
      <fieldset><legend>AI strategy</legend><div className="duration-chips">{([["full_cinema", "Full Cinema"], ["hybrid", "Smart Hybrid"], ["hook_only", "Hook Only"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={aiStrategy === value} onClick={() => setAiStrategy(value)}>{label}</button>)}</div></fieldset></div>
      <label>Style Bible <small>Editable visual direction</small><textarea rows={3} value={styleBible} onChange={(event) => setStyleBible(event.target.value)} /></label>
      <div className="style-presets">{["Documentary Realism", "Neo-Noir Drama", "Clean Tech Explainer", "Warm Historical"].map((preset) => <button type="button" key={preset} className="text-button" onClick={() => setStyleBible(preset + ": consistent palette, deliberate framing, coherent visual motifs.")}>{preset}</button>)}</div>
      <label className="checkbox"><input type="checkbox" checked={fallbackOnCap} onChange={(event) => setFallbackOnCap(event.target.checked)} /> <span>Fallback to Pixabay if the $26.50 cap is reached</span></label>
      <label className="checkbox checkbox-detailed"><input type="checkbox" checked={includePresenter} onChange={(event) => setIncludePresenter(event.target.checked)} /> <span>Include AI presenter in scenes <small>Off by default · Guides AI Cinema video prompts to depict an on-screen presenter (separate from Podcast Studio hosts; Full Cinema outros are always AI-generated, never the legacy avatar)</small></span></label>
      <label className="checkbox checkbox-detailed"><input type="checkbox" checked={aiLipsyncEnabled} onChange={(event) => setAiLipsyncEnabled(event.target.checked)} /> <span>Talking Close-Up Lip-Sync (MuseTalk v1.5) <small>Off by default (~${podcastLipsyncEst.per_speaking_minute_usd.toFixed(3)}/speaking min on L4) · Runs MuseTalk only on beats marked <code>[TALK]</code> or toggled as Talking Close-Up; skips gracefully if no frontal face is detected</small></span></label>
    </section>}
    {workflowMode === "custom" && <>
      <div className="template-strip"><div><span className="eyebrow">Template</span><strong>{template.name}</strong><small>{template.aspect_ratio} · {template.scene_layouts.length} scene layouts</small></div><select aria-label="Template" value={template.name} onChange={(event) => { const next = templates.find((item) => item.name === event.target.value) || DEFAULT_TEMPLATE; setTemplate(next); setClipAudioMode(next.clip_audio_mode); setCustomFillMode(normalizeCustomFillMode(undefined, next.footage_fill_mode)); }}>{templates.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select><label className="template-file button button-secondary">Import<input type="file" accept="application/json,.json" onChange={importTemplate} /></label><button type="button" className="button button-quiet" onClick={exportTemplate}>Export</button></div>
      <fieldset className="audio-mode-picker"><legend>Clip audio mode</legend><div className="duration-chips" role="group" aria-label="Clip audio mode">{([["keep_native", "Keep Native"], ["replace_tts", "Replace with AI Voice"], ["hybrid", "Hybrid"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={clipAudioMode === value} onClick={() => setClipAudioMode(value)}>{label}</button>)}</div><small>{clipAudioMode === "keep_native" ? "Use native clip audio when it exists." : clipAudioMode === "replace_tts" ? "Strip clip audio and use AI voice." : "Blend native audio with AI voice using short crossfades."}</small></fieldset>
      <fieldset className="audio-mode-picker"><legend>Unmatched scene fallback</legend><div className="duration-chips" role="group" aria-label="Unmatched scene fallback mode">{([["smart_pixabay", "Smart + Pixabay"], ["custom_only_cycle", "Custom only (Cycle)"], ["strict_manual", "Strict manual"]] as const).map(([value, label]) => <button type="button" key={value} aria-pressed={customFillMode === value} onClick={() => setCustomFillMode(value)}>{label}</button>)}</div><small>{customFillMode === "smart_pixabay" ? "Semantically matches your R2 clips by label, tags & notes; fills unmatched scenes with topic-matched Pixabay stock." : customFillMode === "custom_only_cycle" ? "Uses only your R2 assets, intelligently cycling highest-scoring clips with varied framing when clips are fewer than scenes." : "Honors explicit assignments only and warns before rendering if any scene has no assigned asset."}</small></fieldset>
    </>}
    {workflowMode === "podcast" && (
      <section className="cinema-controls podcast-studio-controls" aria-label="Podcast Studio controls">
        <div className="podcast-vault-shortcut">
          <div>
            <strong className="podcast-vault-heading">
              Dual-Host Kokoro Podcast Studio
              {typeof verifiedPodcastAssetsCount === "number" && (
                <span className={"pv-count-pill" + (verifiedPodcastAssetsCount > 0 ? " is-ready" : "")}>
                  <CheckCircle2 size={12} aria-hidden="true" />
                  {verifiedPodcastAssetsCount} verified {verifiedPodcastAssetsCount === 1 ? "slide" : "slides"} ready
                </span>
              )}
            </strong>
            <small>Synthesizes isolated male &amp; female Kokoro speaker tracks directly from your script (or use an optional uploaded audio file in Review).</small>
          </div>
          {onOpenPodcastVault && (
            <button type="button" className="button button-secondary" onClick={onOpenPodcastVault}>
              <Sparkles size={15} aria-hidden="true" /> Open Podcast Assets
            </button>
          )}
        </div>
        <div className="control-grid">
          <label>
            Host A voice <small>Male Kokoro</small>
            <select aria-label="Host A male Kokoro voice" value={hostAVoice} onChange={(event) => setHostAVoice(event.target.value)}>
              {KOKORO_MALE_VOICES.map((voice) => <option key={voice.id} value={voice.id}>{voice.label}</option>)}
            </select>
          </label>
          <label>
            Host B voice <small>Female Kokoro</small>
            <select aria-label="Host B female Kokoro voice" value={hostBVoice} onChange={(event) => setHostBVoice(event.target.value)}>
              {KOKORO_FEMALE_VOICES.map((voice) => <option key={voice.id} value={voice.id}>{voice.label}</option>)}
            </select>
          </label>
        </div>
        <details className="podcast-visual-settings">
          <summary><span>Studio &amp; Visual Settings</span><span className="podcast-visual-summary">{format} · {podcastCutawayShort} · {podcastDisplayShort} · MuseTalk {podcastLipsyncEnabled ? "On" : "Off"}</span></summary>
        <fieldset className="audio-mode-picker">
          <legend>Cutaway mode</legend>
          <div className="selector-grid" role="group" aria-label="Podcast cutaway mode">
            {([
              ["verified_and_pixabay", "Strict Verified Assets + Pixabay"],
              ["verified_only", "Verified Assets Only"],
              ["hosts_only", "Studio Only"],
            ] as const).map(([value, label]) => (
              <button type="button" key={value} aria-pressed={podcastCutawayMode === value} onClick={() => setPodcastCutawayMode(value)}>{label}</button>
            ))}
          </div>
          <small>
            {podcastCutawayMode === "verified_and_pixabay"
              ? "Tier 1 verified slides (strict negative-tag filter) -> Tier 2 Pixabay only on broad intro/framing beats -> Tier 3 live studio hosts."
              : podcastCutawayMode === "verified_only"
                ? "Uses only verified Podcast Assets that pass strict negative-tag checks; otherwise stays live on studio hosts."
                : "No visual overlays — pure dynamic two-host studio camera direction."}
          </small>
        </fieldset>
        <fieldset className="audio-mode-picker">
          <legend>Default display style</legend>
          <div className="selector-grid" role="group" aria-label="Default cutaway display style">
            {([
              ["showcase_panel", "Over-the-Shoulder Showcase"],
              ["popup_callout", "Pop-Up Callout"],
              ["detail_pip", "Detail + Host PiP"],
            ] as const).map(([value, label]) => (
              <button type="button" key={value} aria-pressed={podcastDisplayMode === value} onClick={() => setPodcastDisplayMode(value)}>{label}</button>
            ))}
          </div>
          <small>
            {podcastDisplayMode === "showcase_panel"
              ? "Hosts stay live in the room while a crisp rounded glass showcase card appears beside (16:9) or above (9:16) the speaker."
              : podcastDisplayMode === "popup_callout"
                ? "Full studio stays visible with a compact upper monitor card clear of faces, captions, and watermark."
                : "High-detail slide fills the safe detail canvas while the speaking host stays live in a rounded corner PiP bubble."}
          </small>
        </fieldset>
        <label className="checkbox checkbox-detailed">
          <input type="checkbox" checked={podcastLipsyncEnabled} onChange={(event) => setPodcastLipsyncEnabled(event.target.checked)} />
          <span>
            Lip-Sync (MuseTalk v1.5)
            <small>
              ~${podcastLipsyncEst.per_speaking_minute_usd.toFixed(3)}/speaking min on Modal L4 (est. ~${podcastLipsyncEst.estimated_usd.toFixed(3)} for ~{Math.round(podcastSpeakingSeconds / 60 * 10) / 10}m) · Selective active-speaker turns only (skips silence &amp; listener shots; falls back cleanly if cap reached)
            </small>
          </span>
        </label>
        </details>
      </section>
    )}
    <form onSubmit={submit}>
      <label>{mode === "generate" ? (podcastMode ? "Podcast topic or HOST_A / HOST_B dialogue" : "Video brief") : "Your full video content — paste everything once"}
        {mode === "generate"
          ? <textarea value={prompt} onChange={(event) => setPrompt(event.target.value)} minLength={3} maxLength={4000} required
              placeholder={podcastMode
                ? "Topic or dialogue script, e.g.:\nHOST_A: Let's inspect how tracheal epithelium clears mucus. [ASSET: Trachea H&E]\nHOST_B: Notice the apical cilia and goblet cells—never confuse it with stratified squamous..."
                : "Describe your video topic, paste a script, or drop key talking points..."} />
          : <textarea value={script} onChange={(event) => setScript(event.target.value)} required
              placeholder={podcastMode
                ? "Title: Respiratory Histology Deep Dive\nFormat: 16:9\n\n## Scene 1 — Trachea Slide\nNarration:\nHOST_A: Look at the pseudostratified ciliated columnar epithelium here. [ASSET: Trachea H&E]\nHOST_B: Every cell reaches the basement membrane, with goblet cells secreting mucus."
                : "Title: My YouTube tutorial\nDuration: 20 minutes\nFormat: 16:9\nThumbnail: Build Your AI Engine\n\n## Scene 1 — Opening\nNarration:\nImagine making videos automatically...\nVisuals:\nA phone displaying a production dashboard\n\n## Scene 2 — How it works\nNarration:\nFirst, create a GitHub repository..."} rows={12} />}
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
        <fieldset className="thumbnail-mode-picker">
          <legend>Thumbnail source</legend>
          <div className="duration-chips" role="group" aria-label="Thumbnail source">
            {([["brand", "Brand Thumbnail"], ["video_frame", "Auto from Video"]] as const).map(([value, label]) => (
              <button type="button" key={value} aria-pressed={thumbnailMode === value} onClick={() => setThumbnailMode(value)}>{label}</button>
            ))}
          </div>
          <small>{thumbnailMode === "brand" ? "LenxiQ branded cover art" : "Picks the sharpest, cleanest frame from the rendered video"}</small>
        </fieldset>
        {!podcastMode && <fieldset className="duration-picker"><legend>Approximate duration <small>{cinemaMode ? "30s–10 min" : "up to 30 min"}</small></legend><div className="duration-chips scrollbar-none [&::-webkit-scrollbar]:hidden" role="group" aria-label="Approximate duration">
          {DURATIONS.filter(([value]) => cinemaMode ? (value >= 30 && value <= MAX_AI_CINEMA_SECONDS) : (value === 0 || value >= 60)).map(([value, label]) => <button type="button" key={value} aria-pressed={duration === value} onClick={() => { setDurationChosen(true); setDuration(value); }}>{label}</button>)}
        </div></fieldset>}
        {podcastMode ? <p className="workflow-help">Dual-Host Kokoro script-driven (or optional uploaded audio) · no duration cap</p> : duration === 0 && <label>Minutes<input type="number" min="1" max={MAX_VIDEO_MINUTES} step="any" value={custom} onChange={(event) => setCustom(event.target.value)} required /></label>}
      </div>
      {mode === "generate" && !durationChosen && durationFromBrief(prompt) && durationFromBrief(prompt) !== duration &&
        <p className="text-sm text-[var(--muted)]">Using the duration in your brief. You can override it above.</p>}
      <div className="composer-footer">
        {mode === "generate"
          ? <label className="checkbox"><input type="checkbox" checked={review} onChange={(event) => setReview(event.target.checked)} /> Review the script before rendering</label>
          : <button type="button" className="text-button" disabled={disabled} onClick={() => edit({
              title: "New production", description: "", tags: [], format: podcastMode && !formatChosen ? "16:9" : format,
              thumbnail_mode: thumbnailMode,
              duration_seconds: duration || Math.round(Number(custom) * 60) || 180,
              custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, avatar_mode: "off",
              ...(podcastMode ? { ...activePodcastSettings, show_captions: true } : {}),
              ...(customCreation ? { template, template_id: template.id, clip_audio_mode: clipAudioMode, footage_fill_mode: footageFillMode, custom_fill_mode: customFillMode } : {}),
              scenes: [{ scene_number: 1, narration: "", search_queries: ["cinematic b-roll"] }],
            })}>Start with a blank scene</button>}
      </div>
      {(() => {
        const activeSeconds = duration || Math.round(Number(custom) * 60) || 180;
        const durationLabel = podcastMode ? "Source audio" : activeSeconds < 120 ? `${activeSeconds}s` : `${Math.round(activeSeconds / 60)}m`;
        const submitLabel = importing ? "Preparing…" : busy ? (cinemaMode ? "Queueing…" : "Generating…") : mode === "paste" ? "Parse & review" : workflowMode === "podcast" ? "Prepare Podcast" : workflowMode === "custom" ? "Create Custom" : cinemaMode ? "Generate / Queue" : review ? "Generate script" : "Create Auto Video";
        const submitDisabled = disabled || busy || importing || (mode === "generate" ? prompt.trim().length < 3 : !script.trim());
        const cinemaEstimate = cinemaMode && mode === "generate" ? estimateModalVideo({ durationMinutes: Math.max(1, Math.ceil(activeSeconds / 60)), durationSeconds: activeSeconds, quality: aiTier, mode: aiStrategy, format }) : null;
        const cinemaTalkingCount = (prompt.match(/\[\s*TALK\s*\]/gi) || []).length;
        const cinemaLipsyncAddon = cinemaEstimate && aiLipsyncEnabled
          ? estimateMuseTalkLipSync({ talkingBeatCount: Math.max(1, cinemaTalkingCount || Math.min(2, cinemaEstimate.ai_beats)), visibleHostRatio: 1, gpuType: "L4" })
          : null;
        const podcastEstimate = podcastMode && podcastLipsyncEnabled ? podcastLipsyncEst : null;
        const totalEstUsd = cinemaEstimate
          ? cinemaEstimate.estimated_usd + (cinemaLipsyncAddon?.estimated_usd ?? 0)
          : podcastEstimate
            ? podcastEstimate.estimated_usd
            : null;
        const totalReservedUsd = cinemaEstimate
          ? cinemaEstimate.reserved_usd + (cinemaLipsyncAddon?.reserved_usd ?? 0)
          : podcastEstimate
            ? podcastEstimate.reserved_usd
            : 0;
        const remaining = totalEstUsd !== null ? Math.max(0, MODAL_APP_HARD_CAP_USD - totalReservedUsd) : 0;
        const isWarning = totalEstUsd !== null && totalReservedUsd >= MODAL_SOFT_WARNING_USD;
        return <div className={"sticky-action-bar" + (isWarning ? " is-warning" : "")}>
          <span>{totalEstUsd !== null ? <><strong>Est. ~${totalEstUsd.toFixed(totalEstUsd < 0.1 ? 3 : 2)}</strong> · ${remaining.toFixed(2)} left{podcastEstimate ? <small>MuseTalk L4 lip-sync</small> : cinemaLipsyncAddon ? <small>Wan2.2 + MuseTalk</small> : null}{isWarning && <small>Near the safe cap</small>}</> : <><strong>{workflowMode === "podcast" ? "Podcast" : workflowMode === "custom" ? "Custom" : cinemaMode ? "AI Cinema" : "Auto"}</strong> · {workflowMode === "custom" && mode !== "paste" ? template.aspect_ratio : format} · {durationLabel}</>}</span>
          <button className="button button-primary" type="submit" disabled={submitDisabled}>{submitLabel}{(busy || importing) ? <LoaderCircle className="spinner" size={16} /> : <ArrowRight size={16} />}</button>
        </div>;
      })()}
    </form>
  </section>;
}
