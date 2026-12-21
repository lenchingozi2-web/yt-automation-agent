import { type FormEvent, useRef, useState } from "react";
import { ArrowRight, Clapperboard, FileText, LoaderCircle, Monitor, Smartphone, Sparkles } from "lucide-react";
import { durationFromBrief, type Draft } from "@/src/lib/studio";
import { parseFullScript } from "@/src/lib/studio-import";
import { MAX_VIDEO_MINUTES } from "@/src/lib/studio-limits";

const DURATIONS = [[60, "1 minute"], [90, "90 seconds"], [180, "3 minutes"], [300, "5 minutes"], [480, "8 minutes"], [600, "10 minutes"], [720, "12 minutes"], [900, "15 minutes"], [1200, "20 minutes"], [1500, "25 minutes"], [1800, "30 minutes"], [0, "Custom"]] as const;

export function Composer({ id, busy, disabled, generate, edit, enrich, onWorkflowModeChange }: {
  id: string;
  busy: boolean;
  disabled: boolean;
  generate: (prompt: string, seconds: number, format: Draft["format"], review: boolean, requestId: string, customCreation: boolean, podcastMode: boolean) => Promise<boolean>;
  edit: (draft: Draft, notes?: string[]) => void;
  enrich: (draft: Draft, notes: string[]) => Promise<{draft: Draft; notes: string[]}>;
  onWorkflowModeChange?: (mode: "auto" | "custom" | "podcast") => void;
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
  const [workflowMode, setWorkflowMode] = useState<"auto" | "custom" | "podcast">("auto");
  const customCreation = workflowMode !== "auto";
  const podcastMode = workflowMode === "podcast";
  function chooseWorkflow(next: "auto" | "custom" | "podcast") {
    setWorkflowMode(next);
    onWorkflowModeChange?.(next);
  }
  const request = useRef<{ signature: string; id: string } | null>(null);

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
        if (script.trim().startsWith("{") || script.trim().startsWith("[")) edit({ ...imported.drafts[0], custom_creation: customCreation || podcastMode, podcast_mode: podcastMode }, imported.notes);
        else {
          try {
            const prepared = await enrich(imported.drafts[0], imported.notes);
            edit({ ...prepared.draft, custom_creation: customCreation || podcastMode, podcast_mode: podcastMode }, prepared.notes);
          } catch {
            edit({ ...imported.drafts[0], custom_creation: customCreation || podcastMode, podcast_mode: podcastMode }, [...imported.notes, "AI visual planning unavailable; review the contextual fallback searches."]);
          }
        }
      } catch (error) {
        setPasteError(error instanceof Error ? error.message : "Studio could not parse the pasted content.");
      } finally { setImporting(false); }
      return;
    }
    const needsReview = review || customCreation;
    const signature = JSON.stringify([prompt.trim(), seconds, format, needsReview, customCreation, podcastMode]);
    if (request.current?.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    const current = request.current;
    void generate(prompt.trim(), seconds, format, needsReview, current.id, customCreation, podcastMode).then((completed) => {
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
        <button type="button" aria-pressed={workflowMode === "auto"} onClick={() => chooseWorkflow("auto")}>Auto Video</button>
        <button type="button" aria-pressed={workflowMode === "custom"} onClick={() => chooseWorkflow("custom")}>Custom Video</button>
        <button type="button" aria-pressed={workflowMode === "podcast"} onClick={() => chooseWorkflow("podcast")}>Podcast Studio</button>
      </div>
      <p className="workflow-help">{workflowMode === "auto" ? "Brief or script with Pixabay media, narration, and Kokoro where available." : workflowMode === "custom" ? "Use your R2 clips, images, avatar placement, and audio-library tracks." : "Upload a podcast track for two inward-facing seated hosts, with speech-following dialogue motion. Hosts Only or Sparse Cutaways."}</p>
    </fieldset>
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
        <fieldset>
          <legend>Format</legend>
          <div className="format-switch">
            <button type="button" aria-pressed={format === "16:9"} onClick={() => { setFormat("16:9"); setFormatChosen(true); }}><Monitor size={17} /> Landscape <small>16:9</small></button>
            <button type="button" aria-pressed={format === "9:16"} onClick={() => { setFormat("9:16"); setFormatChosen(true); }}><Smartphone size={17} /> Portrait <small>9:16</small></button>
          </div>
        </fieldset>
        {!podcastMode && <fieldset className="duration-picker"><legend>Approximate duration <small>up to 30 min</small></legend><div className="duration-chips" role="group" aria-label="Approximate duration">
          {DURATIONS.map(([value, label]) => <button type="button" key={value} aria-pressed={duration === value} onClick={() => { setDurationChosen(true); setDuration(value); }}>{label.replace(" seconds", "s").replace(" minute", "m").replace(" minutes", "m")}</button>)}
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
              custom_creation: customCreation || podcastMode, podcast_mode: podcastMode, avatar_mode: "off", scenes: [{ scene_number: 1, narration: "", search_queries: ["cinematic b-roll"] }],
            })}>Start with a blank scene</button>}
        <button className="button button-primary" disabled={disabled || importing || (mode === "generate" ? prompt.trim().length < 3 : !script.trim())}>
          {importing ? "Preparing metadata and footage…" : busy ? "Generating script…" : mode === "paste" ? "Parse & review all scenes" : workflowMode === "podcast" ? "Prepare Podcast Studio" : workflowMode === "custom" ? "Create Custom Video" : review ? "Generate script" : "Create Auto Video"}
          {busy || importing ? <LoaderCircle className="spinner" size={17} /> : <ArrowRight size={17} />}
        </button>
      </div>
    </form>
  </section>;
}
