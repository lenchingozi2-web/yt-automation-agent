import { useDeferredValue, useMemo, useRef, useState } from "react";
import Image from "next/image";
import { ArrowUpRight, Clapperboard, Download, Film, LoaderCircle, Megaphone, Play, RefreshCw, Search, Trash2, X } from "lucide-react";
import { canRetryYouTubeThumbnail, groupProductions, promotionAvailable, promotionPending, youtubePublishAction, youtubeStudioUrl, type Draft, type RevisionMode, type StudioVideo } from "@/src/lib/studio";
import type { DownloadVariant } from "@/src/lib/studio-download";
import { communityPostFor, formatLagosPublishInput, formatYouTubeTime, parseLagosPublishTime, teaserDraft } from "@/src/lib/studio-growth";
import { Modal, Notice, type Feedback } from "./studio-shell";
import { StudioPicker } from "./studio-picker";

const FILTERS = ["All", "Rendering", "Ready for Review", "Published", "Attention"] as const;
type Filter = typeof FILTERS[number];
const PAGE_SIZE = 8;
const dateFormat = new Intl.DateTimeFormat("en-NG", { day: "numeric", month: "short", timeZone: "Africa/Lagos" });
const timeFormat = new Intl.DateTimeFormat("en-NG", { hour: "numeric", minute: "2-digit", timeZone: "Africa/Lagos" });

function clock(value?: string) {
  return value && Number.isFinite(Date.parse(value)) ? timeFormat.format(new Date(value)) + " WAT" : "";
}

function renderTime(video: StudioVideo) {
  const seconds = Math.round((Date.parse(video.completed_at ?? "") - Date.parse(video.render_started_at ?? "")) / 1000);
  if (!Number.isFinite(seconds) || seconds < 1) return "";
  return seconds < 60 ? seconds + " sec" : Math.floor(seconds / 60) + " min " + seconds % 60 + " sec";
}

function videoState(video: StudioVideo) {
  if (video.status === "failed") return { label: video.revision ? "Revision failed" : "Render failed", tone: "error", filter: "Attention" };
  if (video.status === "rendering") return { label: video.revision ? "Rendering revision" : video.progress_note?.startsWith("Writing the selected video") ? "Writing script" : "Rendering", tone: "active", filter: "Rendering" };
  if (video.status === "pending") return { label: video.revision ? "Revision queued" : "Queued", tone: "muted", filter: "Rendering" };
  if (video.youtube_url && video.thumbnail_publish_status === "failed") {
    return { label: "Thumbnail needs attention", tone: "error", filter: "Attention" };
  }
  if (video.youtube_url) {
    if (["completed", "skipped"].includes(video.promotion_status ?? "")) return { label: "Cleaning up Studio copy", tone: "active", filter: "Published" };
    if (promotionAvailable(video)) return { label: video.promotion_status === "in_progress" ? "Promotion in progress" : "Uploaded · Promotion optional", tone: "success", filter: "Published" };
    return { label: "Uploaded to YouTube", tone: "success", filter: "Published" };
  }

  if (video.publish_status === "uploading") return { label: "Uploading to YouTube", tone: "active", filter: "Rendering" };
  if (video.publish_status === "pending") return { label: "Upload queued", tone: "active", filter: "Rendering" };
  if (video.publish_status === "upload_uncertain") return { label: "Check YouTube Studio", tone: "error", filter: "Attention" };
  if (video.publish_status === "failed") return { label: "Upload needs attention", tone: "error", filter: "Attention" };
  if (["auth_required", "not_configured"].includes(video.publish_status ?? "")) return { label: "YouTube reconnect required", tone: "error", filter: "Attention" };
  if (video.publish_status === "retry") return { label: "Upload retry scheduled", tone: "error", filter: "Attention" };
  if (video.video_url && !video.publish_approved_at) return { label: "Ready for review", tone: "success", filter: "Ready for Review" };
  return { label: "MP4 ready", tone: "success", filter: "Ready for Review" };
}

function formattedDuration(video: StudioVideo) {
  const total = Math.max(0, Math.round(video.actual_duration_seconds || video.duration_seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function workflowLabel(video: StudioVideo) {
  return video.ai_cinema_mode ? "AI Cinema" : video.podcast_mode ? "Podcast Studio" : video.custom_creation ? "Custom Video" : "Auto Video";
}

function progressStep(video: StudioVideo) {
  if (video.status === "pending") return 1;
  if (video.status === "rendering") return video.progress_note?.toLowerCase().includes("visual") ? 2 : 1;
  if (video.status === "completed" || video.video_url) return 4;
  return 0;
}

function Thumbnail({ video }: { video: StudioVideo }) {
  return <div className="thumbnail">
    {video.thumbnail_url
      ? <Image src={video.thumbnail_url} width={200} height={112} alt="" unoptimized />
      : <Film size={24} aria-hidden="true" />}
    <span>{formattedDuration(video)}</span>
  </div>;
}

export type RevisionInput = {
  direction: string; scene?: number; mode?: RevisionMode; narration?: string; footage?: string; requestId: string;
};

function RevisionForm({ video, busy, submit }: {
  video: StudioVideo; busy: boolean; submit: (input: RevisionInput) => Promise<void>;
}) {
  const [scene, setScene] = useState("");
  const [mode, setMode] = useState<RevisionMode | "auto">("auto");
  const [direction, setDirection] = useState("");
  const [narration, setNarration] = useState("");
  const [footage, setFootage] = useState("");
  const requestId = useRef("");
  const original = video.scenes[Number(scene) - 1];
  return <form className="revision-form" onChange={() => { requestId.current = ""; }} onSubmit={(event) => {
    event.preventDefault();
    requestId.current ||= crypto.randomUUID();
    void submit({ scene: scene ? Number(scene) : undefined, mode: mode === "auto" ? undefined : mode,
      direction, narration: narration.trim() !== original?.narration ? narration : undefined,
      footage: footage.trim() !== original?.search_queries.join(", ") ? footage : undefined,
      requestId: requestId.current });
  }}>
    <label>What should change?
      <textarea rows={2} maxLength={1600} value={direction} onChange={(event) => setDirection(event.target.value)}
        placeholder="Scene 5 lacks voice" />
    </label>
    <div className="revision-fields">
      <label>Scene
        <StudioPicker value={scene} onChange={(value) => { const selected = video.scenes[Number(value) - 1]; setScene(value); setNarration(selected?.narration || ""); setFootage(selected?.search_queries.join(", ") || ""); }} options={[{ value: "", label: "From your instructions" }, ...video.scenes.map((item) => ({ value: String(item.scene_number), label: `Scene ${item.scene_number}` }))]} ariaLabel="Revision scene" />
      </label>
      <label>Change
        <StudioPicker value={mode} onChange={(value) => setMode(value as RevisionMode | "auto")} options={[{ value: "auto", label: "From your instructions" }, { value: "audio", label: "Repair voice" }, { value: "visual", label: "Replace footage" }, { value: "rewrite", label: "Rewrite scene" }]} ariaLabel="Revision type" />
      </label>
    </div>
    {original && <details>
      <summary>Edit the scene directly</summary>
      <label>Narration<textarea rows={3} maxLength={800} value={narration} placeholder={original.narration}
        onChange={(event) => setNarration(event.target.value)} /></label>
      <label>Footage search terms <small>Separated by commas</small>
        <input maxLength={350} value={footage} placeholder={original.search_queries.join(", ")} onChange={(event) => setFootage(event.target.value)} />
      </label>
    </details>}
    <button type="submit" className="button button-primary" disabled={busy}>
      {busy ? <LoaderCircle size={16} className="spinner" /> : <RefreshCw size={16} />} {busy ? "Queuing…" : "Render revision"}
    </button>
  </form>;
}

function Preview({ video, close, approve, revise, retryThumbnail, promote, downloadVideo, downloadingId, busy, feedback, latest, editable }: {
  video: StudioVideo; close: () => void; approve: (publishAt?: string) => Promise<boolean>;
  promote: () => void;
  downloadVideo: (video: StudioVideo, variant?: DownloadVariant) => Promise<void>;
  downloadingId: string | null;
  revise: (input: RevisionInput) => Promise<boolean>; retryThumbnail: () => Promise<boolean>; busy: boolean; feedback: Feedback | null;
  latest: boolean; editable: boolean;
}) {
  const [failed, setFailed] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [playerVersion, setPlayerVersion] = useState(0);
  const [editing, setEditing] = useState(!video.video_url && !video.youtube_url);
  const [attempted, setAttempted] = useState(false);
  const [openedAt] = useState(Date.now);
  const [schedule, setSchedule] = useState(() => formatLagosPublishInput(video.publish_at));
  const [showSchedule, setShowSchedule] = useState(Boolean(video.publish_at));
  const player = useRef<HTMLVideoElement>(null);
  const youtubeEdit = youtubeStudioUrl(video);
  const thumbnailFailed = video.thumbnail_publish_status === "failed";
  const publishAction = youtubePublishAction(video);
  const queued = !publishAction && ["pending", "uploading"].includes(video.publish_status ?? "");
  const release = showSchedule ? parseLagosPublishTime(schedule) : undefined;
  const publishLabel = showSchedule ? "Approve & schedule on YouTube"
    : publishAction === "approve" ? "Approve & publish on YouTube" : "Retry YouTube upload";
  const scheduled = video.publish_at && Date.parse(video.publish_at) > openedAt;
  const releaseInvalid = showSchedule && (!release || Date.parse(release) < openedAt + 15 * 60_000);
  const downloadingReview = downloadingId === `${video.id}:review`;
  const downloadingMaster = downloadingId === `${video.id}:master`;
  const canDownload = video.status === "completed" && (Boolean(video.video_url) || Boolean(video.has_full_quality_master));
  async function send() {
    setAttempted(true);
    if (await approve(release)) setConfirming(false);
  }
  return <Modal titleId="preview-title" close={close} className="preview-dialog">
    <header className="dialog-header">
      <div><p>{video.revision ? "Scene " + video.revision.scene_number + " revision" : video.video_url ? (video.preview_resolution ? "Review proxy · " + video.preview_resolution + "p" : "Video preview") : "YouTube upload"}</p>
        <h2 id="preview-title">{video.title}</h2></div>
      <button className="icon-button" aria-label="Close preview" onClick={close}><X size={20} /></button>
    </header>
    <div className="preview-body">
      {video.video_url && <video key={playerVersion} ref={player} src={video.video_url} poster={video.thumbnail_url || undefined} controls playsInline preload="metadata"
        className={video.format === "9:16" ? "vertical" : ""} aria-label={video.title}
        onCanPlay={() => setFailed(false)} onError={() => setFailed(true)} />}
      {failed && <div className="media-error" role="alert">The preview could not load. <button type="button" className="text-button" onClick={() => {
        setFailed(false);
        setPlayerVersion((version) => version + 1);
      }}>Retry playback</button> or use Download MP4.</div>}
      {video.fallback_used === true && <p className="queue-warning" role="alert">
        <strong>Stock fallback used{video.fallback_clip_count ? ` (${video.fallback_clip_count} clip${video.fallback_clip_count === 1 ? "" : "s"})` : ""}.</strong>{" "}
        {video.fallback_reason || "One or more AI Cinema scenes could not render on Modal and used stock footage instead."}
      </p>}
      {video.video_url && video.preview_resolution && video.preview_resolution < 1080 && <p className="review-note" role="status">
        <strong>Review proxy: {video.preview_resolution}p.</strong> The browser preview is storage-compressed. Final render: {video.has_full_quality_master ? "1080p master" : "same as review proxy"}.
        {video.has_full_quality_master
          ? " Use Download Master below to save the full-resolution MP4 directly to your device."
          : " Review its resolution before approving any upload."}
      </p>}
      {!!video.scene_times?.length && video.video_url && <label className="preview-scenes">Jump to scene
        <StudioPicker value="" onChange={(value) => { if (player.current && value) player.current.currentTime = Number(value); }} options={[{ value: "", label: "Choose a scene" }, ...video.scene_times.map(({ scene_number, start }) => ({ value: String(start), label: `Scene ${scene_number} · ${Math.floor(start / 60)}:${String(Math.floor(start % 60)).padStart(2, "0")}` }))]} ariaLabel="Jump to scene" />
      </label>}
      {!!video.sources?.length && <details className="preview-sources">
        <summary>Research sources</summary>
        <ul>{video.sources.map((source) => <li key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ul>
      </details>}
      {youtubeEdit && <section className="revision-panel" aria-label="YouTube upload details">
        <p className="review-note">{scheduled ? "Scheduled for " + new Intl.DateTimeFormat("en-NG", { dateStyle: "medium", timeStyle: "short", timeZone: "Africa/Lagos" }).format(new Date(video.publish_at!)) + " WAT."
          : video.publish_at ? "Check the current visibility in YouTube Studio."
          : video.youtube_visibility_at_upload === "public" ? "YouTube accepted the public upload."
          : video.youtube_visibility_at_upload ? `YouTube reported ${video.youtube_visibility_at_upload} visibility. Check YouTube Studio to review it.`
          : "Manage this video’s visibility in YouTube Studio."}</p>
        {["pending", "retry"].includes(video.thumbnail_publish_status ?? "") && <p className="review-note" role="status">
          YouTube thumbnail is queued. Studio will retry if processing is delayed.
        </p>}
        {thumbnailFailed && <div className="grid gap-2">
          <p className="review-note">{video.progress_note || "YouTube did not accept the custom thumbnail."}</p>
          {video.progress_note?.includes("HTTP 403") && <p className="review-note">
            Custom thumbnails require channel verification. <a className="text-button" href="https://www.youtube.com/verify" target="_blank" rel="noreferrer">Verify on YouTube</a>
          </p>}
          {canRetryYouTubeThumbnail(video) && <button type="button" className="button button-secondary justify-self-start" disabled={busy}
            onClick={async () => { setAttempted(true); if (await retryThumbnail()) close(); }}>
            <RefreshCw size={16} /> Retry thumbnail
          </button>}
        </div>}
      </section>}
      {!!video.youtube_chapters?.length && <details className="preview-sources">
        <summary>Video chapters</summary>
        <ul>{video.youtube_chapters.map(({ start, title }) => <li key={start}>{formatYouTubeTime(start)} {title}</li>)}</ul>
      </details>}
      {editing && <div className="revision-panel">
        {attempted && feedback?.kind === "error" && <Notice feedback={feedback} />}
        <p className="review-note">{video.scene_times?.length && video.video_url
          ? "Your current preview stays available while Studio renders the revision."
          : "This preview has no saved scene timings for a targeted revision."}</p>
        {!!video.scene_times?.length && video.video_url && <RevisionForm video={video} busy={busy} submit={async (input) => { setAttempted(true); if (await revise(input)) close(); }} />}
      </div>}
    </div>
    <footer className="dialog-footer preview-footer">
      {!latest && <p className="review-note">Earlier version</p>}
      {!editing && feedback && <Notice feedback={feedback} />}
      {!editing && queued && <p className="review-note" role="status">{video.publish_status === "uploading"
        ? (video.progress_note || "Uploading to YouTube.") + " You can close this window while it runs." : "Approved. Waiting for the YouTube upload worker."}</p>}
      {!editing && publishAction && <details open={showSchedule} onToggle={(event) => setShowSchedule(event.currentTarget.open)}>
        <summary>Schedule release</summary>
        <label>Release time (WAT)<input type="datetime-local" value={schedule}
          min={formatLagosPublishInput(new Date(openedAt + 16 * 60_000).toISOString())}
          onChange={(event) => setSchedule(event.target.value)} /></label>
        <p className="review-note">Choose a time at least 15 minutes ahead. YouTube keeps the upload private until release.</p>
      </details>}
      {!editing && publishAction && !confirming && <p className="review-note">{publishAction === "recheck"
        ? "Check YouTube Studio for an existing copy before retrying." : showSchedule ? "Approval queues the upload and schedules its public release." : "Review the preview or download the MP4 to your phone. Approval queues a public upload."}</p>}
      {!editing && publishAction === "recheck" && confirming && <p id="publish-confirmation" className="review-note" role="status">
        Confirm that you checked YouTube Studio and found no existing copy. {showSchedule ? "The retry will schedule the public release." : "The retry will request a public upload."}
      </p>}
      {!editing && video.publish_error && !queued && <p className="video-problem" role="status">
        {video.publish_error}{video.publish_status === "retry" && clock(video.publish_retry_at) && " Next attempt after " + clock(video.publish_retry_at) + "."}
      </p>}
      <div className="preview-actions">
        {promotionAvailable(video) && <button type="button" className="button button-secondary" onClick={promote}>
          <Megaphone size={16} /> Promote this video
        </button>}
        {canDownload && <button type="button" className="button button-secondary" disabled={downloadingReview || downloadingMaster} onClick={() => void downloadVideo(video, "review")}>
          {downloadingReview ? <LoaderCircle size={16} className="spinner" /> : <Download size={17} />} {video.has_full_quality_master ? "Download Review MP4" : "Download MP4"}
        </button>}
        {canDownload && video.has_full_quality_master && <button type="button" className="button button-secondary" disabled={downloadingReview || downloadingMaster} onClick={() => void downloadVideo(video, "master")}>
          {downloadingMaster ? <LoaderCircle size={16} className="spinner" /> : <Download size={17} />} Download Master
        </button>}
        {youtubeEdit && <a className="button button-secondary" href={youtubeEdit} target="_blank" rel="noreferrer">YouTube Studio <ArrowUpRight size={17} /></a>}
        {editable && !!video.scenes.length && video.video_url && <button type="button" className="button button-secondary" disabled={busy} onClick={() => {
          setEditing(!editing); setAttempted(false); setConfirming(false); if (!editing) player.current?.pause();
        }}>{editing ? "Close editor" : "Regenerate or edit"}</button>}
        {publishAction === "recheck" && !editing && <a className="button button-secondary" href="https://studio.youtube.com/" target="_blank" rel="noreferrer">Check YouTube Studio <ArrowUpRight size={17} /></a>}
        {publishAction && !editing && confirming && <button type="button" className="button button-secondary" disabled={busy} onClick={() => setConfirming(false)}>Cancel</button>}
        {publishAction && !editing && <button type="button" className="button button-primary" disabled={busy || releaseInvalid}
          aria-describedby={confirming ? "publish-confirmation" : undefined} onClick={() => {
            player.current?.pause();
            if (publishAction !== "recheck" || confirming) void send();
            else { setAttempted(false); setConfirming(true); }
          }}>
          {busy && attempted && <LoaderCircle size={16} className="spinner" />}
          {busy && attempted ? "Sending approval…" : confirming ? "Confirm retry" : publishLabel}
        </button>}
      </div>
    </footer>
  </Modal>;
}

function PromotionDialog({ video, close, createShort, resolvePromotion, busy }: {
  video: StudioVideo; close: () => void; createShort: (draft: Draft) => void; resolvePromotion: (action: "finish" | "skip") => Promise<boolean>; busy: boolean;
}) {
  const fullVideo = video.duration_seconds >= 300 || (video.actual_duration_seconds ?? 0) >= 300;
  const teaserOptions = fullVideo ? video.scenes.flatMap((scene) => {
    const draft = teaserDraft(video, scene.scene_number);
    return draft ? [{ scene, draft }] : [];
  }) : [];
  const [teaserScene, setTeaserScene] = useState(() => teaserOptions[0]?.scene.scene_number ?? 0);
  const [copyState, setCopyState] = useState("");
  const post = communityPostFor(video);
  const youtubeEdit = youtubeStudioUrl(video);
  const selectedTeaser = teaserOptions.find(({ scene }) => scene.scene_number === teaserScene)?.draft;
  return <Modal titleId="promotion-title" close={close} className="preview-dialog">
    <header className="dialog-header">
      <div><p>{video.title}</p><h2 id="promotion-title">Promote this video</h2></div>
      <button type="button" className="icon-button" aria-label="Close promotion tools" onClick={close}><X size={20} /></button>
    </header>
    <div className="preview-body promotion-body">
      <p className="review-note">Your uploaded video stays on YouTube. Studio releases the large media files immediately and keeps these promotion tools until you finish or skip.</p>
      <label>YouTube post draft<textarea readOnly rows={4} value={post} /></label>
      <button type="button" className="button button-secondary" onClick={async () => {
        try { await navigator.clipboard.writeText(post); setCopyState("Post copied."); }
        catch { setCopyState("Select the draft text to copy it."); }
      }}>Copy post</button>
      <p className="review-note" role="status">{copyState || "Paste the draft into a YouTube Community post when the video is public."}</p>
      {!!teaserOptions.length && <>
        <label>Teaser start scene
          <StudioPicker value={String(teaserScene)} onChange={(value) => setTeaserScene(Number(value))} options={teaserOptions.map(({ scene }) => ({ value: String(scene.scene_number), label: `Scene ${scene.scene_number}${scene.chapter_title ? " · " + scene.chapter_title : ""}` }))} ariaLabel="Teaser start scene" />
        </label>
        <button type="button" className="button button-secondary" disabled={!selectedTeaser || busy}
          onClick={() => { if (selectedTeaser) { close(); createShort(selectedTeaser); } }}>Draft teaser Short</button>
        <p className="review-note">Review the excerpt before rendering. After uploading the Short, use its Related video field to link this video.</p>
      </>}
      {fullVideo && <p className="review-note">In YouTube Studio, preview an end screen from {formatYouTubeTime((video.actual_duration_seconds || video.duration_seconds) - 15)} and add a related video or playlist.</p>}
    </div>
    <footer className="dialog-footer">
      <a className="button button-secondary" href={video.youtube_url} target="_blank" rel="noreferrer">Open on YouTube <ArrowUpRight size={16} /></a>
      {youtubeEdit && <a className="button button-secondary" href={youtubeEdit} target="_blank" rel="noreferrer">YouTube Studio <ArrowUpRight size={16} /></a>}
      <button className="button button-primary" disabled={busy} onClick={async () => { if (await resolvePromotion("finish")) close(); }}>Done promoting</button>
      <button className="button button-quiet" disabled={busy} onClick={async () => { if (await resolvePromotion("skip")) close(); }}>Skip promotion</button>
    </footer>
  </Modal>;
}

export function ProductionQueue({ videos, loading, error, refreshing, refresh, busy, retry, cancelRender, revise, retryThumbnail, deleteVideo, downloadVideo, downloadingId, feedback, reuse, createShort, changePromotion }: {
  videos: StudioVideo[]; loading: boolean; error: string; refreshing: boolean; refresh: () => void;
  busy: string | null; retry: (video: StudioVideo, publish?: boolean, publishAt?: string) => Promise<boolean>; feedback: Feedback | null;
  retryThumbnail: (video: StudioVideo) => Promise<boolean>;
  cancelRender: (video: StudioVideo) => Promise<boolean>;
  deleteVideo: (video: StudioVideo) => Promise<boolean>;
  downloadVideo: (video: StudioVideo, variant?: DownloadVariant) => Promise<void>;
  downloadingId: string | null;
  revise: (video: StudioVideo, input: RevisionInput) => Promise<boolean>;
  reuse: (video: StudioVideo) => void;
  createShort: (draft: Draft) => void;
  changePromotion: (video: StudioVideo, action: "start" | "finish" | "skip") => Promise<boolean>;
}) {
  const [filter, setFilter] = useState<Filter>("All");
  const [search, setSearch] = useState("");
  const [shown, setShown] = useState(PAGE_SIZE);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [promotionId, setPromotionId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [nowMs] = useState(() => Date.now());
  const query = useDeferredValue(search.trim().toLowerCase());
  const records = useMemo(() => groupProductions(videos).map((production) => ({ ...production, state: videoState(production.latest) })), [videos]);
  const filtered = records.filter(({ latest, state }) => (filter === "All" || state.filter === filter) && (!query || latest.title.toLowerCase().includes(query)));
  const previewGroup = records.find(({ versions }) => versions.some((version) => version.id === previewId));
  const preview = previewGroup?.versions.find((version) => version.id === previewId && version.status === "completed" && (version.video_url || version.youtube_url));
  const promotion = videos.find((video) => video.id === promotionId && promotionPending(video));
  async function openPromotion(video: StudioVideo) {
    if (video.promotion_status === "in_progress" || await changePromotion(video, "start")) {
      setPreviewId(null);
      setPromotionId(video.id);
    }
  }
  const deleting = videos.find(video => video.id === deletingId && ["completed", "failed"].includes(video.status));
  const dateOf = (date?: string) => date && Number.isFinite(Date.parse(date)) ? dateFormat.format(new Date(date)) : "";

  return <section className="panel queue" id="queue" aria-labelledby="queue-title">
    <div className="queue-top">
      <div className="section-heading">
        <div className="section-icon"><Film size={21} /></div>
        <div><h2 id="queue-title">Production queue</h2><p>Track renders, watch previews, download MP4s, and approve uploads.</p></div>
      </div>
      <button className="button button-secondary" disabled={refreshing} onClick={refresh}>
        <RefreshCw size={16} className={refreshing ? "spinner" : ""} /> <span>Refresh</span>
      </button>
    </div>
    <div className="queue-controls">
      <div className="filters" role="group" aria-label="Filter productions">
        {FILTERS.map((name) => <button key={name} aria-pressed={filter === name} onClick={() => { setFilter(name); setShown(PAGE_SIZE); }}>
          {name === "Ready for Review" ? "Review" : name === "Attention" ? "Alerts" : name}<span>{name === "All" ? records.length : records.filter(({ state }) => state.filter === name).length}</span>
        </button>)}
      </div>
      <label className="queue-search"><Search size={17} /><input aria-label="Search recent videos" type="search" value={search}
        onChange={(event) => { setSearch(event.target.value); setShown(PAGE_SIZE); }} placeholder="Search videos" /></label>
    </div>
    {error && <p className="queue-warning" role="status">{videos.length > 0 ? "Showing the last loaded queue. " : ""}{error}</p>}
    {loading ? <div className="queue-empty" role="status"><LoaderCircle size={25} className="spinner" /><p>Loading your production queue…</p></div>
      : filtered.length === 0 ? <div className="queue-empty">
        <Clapperboard size={28} />
        <h3>{query || filter !== "All" ? "No matching videos" : error ? "Queue unavailable" : "No productions yet"}</h3>
        {query || filter !== "All"
          ? <button className="text-button" onClick={() => { setSearch(""); setFilter("All"); setShown(PAGE_SIZE); }}>Clear filters</button>
          : error ? <button className="text-button" disabled={refreshing} onClick={refresh}>Try again</button>
            : <a className="text-button" href="#compose">Create a video</a>}
      </div>
      : <ul className="queue-list">{filtered.slice(0, shown).map(({ id, latest, playable, versions, state }) => {
        const problem = latest.status === "failed" ? latest.error_message : latest.publish_approved_at ? latest.publish_error : "";
        const progress = (latest.status === "rendering" || latest.status === "pending") || latest.thumbnail_publish_status === "failed" ? latest.progress_note : "";
        const waiting = latest.status === "pending" ? clock(latest.created_at) : "";
        const pendingSince = latest.status === "pending" && latest.created_at ? Date.parse(latest.created_at) : NaN;
        const stalePending = Number.isFinite(pendingSince) && nowMs - pendingSince > 10 * 60_000;
        const uploaded = versions.find(promotionAvailable);
        const renderedIn = latest.revision && latest.status === "completed" ? renderTime(latest) : "";
        const downloadTarget = playable || (latest.status === "completed" && latest.has_full_quality_master ? latest : undefined);
        const isRowDownloading = Boolean(downloadTarget && (downloadingId === `${downloadTarget.id}:review` || downloadingId === `${downloadTarget.id}:master`));
        return <li className="queue-row" key={id}>
          <Thumbnail video={playable || latest} />
          <div className="video-info">
            <div className="video-meta"><span className={"status status-" + state.tone}>{state.label}</span><span className="mode-badge">{workflowLabel(latest)}</span>{latest.fallback_used === true && <span className="status status-error" title={latest.fallback_reason || "Stock fallback used for one or more AI Cinema beats"}>Fallback used</span>}<span>{latest.format}</span>{dateOf(latest.created_at) && <span>{dateOf(latest.created_at)}</span>}{latest.automation === "daily" && <span title="Created by the scheduled GitHub Actions producer">Scheduled automatically</span>}</div>
            <h3>{latest.title}</h3>
            {latest.revision && <p>Scene {latest.revision.scene_number} revision{renderedIn && " · Rendered in " + renderedIn}</p>}
            <div className="queue-progress" aria-label="Audio, Visuals, Stitch, Ready progress">{["Audio", "Visuals", "Stitch", "Ready"].map((step, index) => <span className={index < progressStep(latest) ? "done" : ""} key={step}>{step}</span>)}</div>
            {problem ? <p className="video-problem">{problem}</p> : stalePending ? <p className="queue-warning" role="alert">Still waiting for the render worker since {waiting}. The worker dispatch may be failing — check STUDIO_GITHUB_DISPATCH_TOKEN (Actions read/write) in Jarvis settings.</p>
              : progress ? <p role="status">{progress}</p>
              : latest.status === "pending" ? <p role="status">Waiting for the render worker{waiting && " since " + waiting}.</p>
              : latest.description ? <p className="video-description">{latest.description}</p> : null}
            {latest.preview_expired_at && !playable && <p>{promotionPending(latest) ? "Large Studio files released. Choose whether to promote this video." : "Studio copy released. The YouTube video is unchanged."}</p>}
          </div>
          <div className="video-actions">
            {playable && <button className="button button-secondary" onClick={() => setPreviewId(playable.id)}>
              <Play size={15} /> {playable.id !== latest.id ? "Preview previous version"
                : playable.youtube_url || playable.publish_approved_at ? "Preview" : latest.revision ? "Review revision" : "Review video"}
            </button>}
            {downloadTarget && <button type="button" className="button button-secondary" disabled={isRowDownloading} onClick={() => void downloadVideo(downloadTarget, downloadTarget.video_url ? "review" : "master")}>
              {isRowDownloading ? <LoaderCircle size={15} className="spinner" /> : <Download size={15} />} Download
            </button>}
            {downloadTarget?.has_full_quality_master && downloadTarget.video_url && <button type="button" className="button button-quiet" disabled={isRowDownloading} onClick={() => void downloadVideo(downloadTarget, "master")}>
              <Download size={14} /> Master
            </button>}
            {latest.youtube_url && !playable && <button className="button button-secondary" onClick={() => setPreviewId(latest.id)}>
              YouTube details
            </button>}
            {uploaded && <>
              <button type="button" className="button button-secondary" disabled={!!busy} onClick={() => void openPromotion(uploaded)}>
                <Megaphone size={15} /> {uploaded.promotion_status === "in_progress" ? "Continue promotion" : "Promote this video"}
              </button>
              <button type="button" className="text-button" disabled={!!busy} onClick={() => void changePromotion(uploaded, "skip")}>Skip promotion</button>
            </>}
            {(latest.status === "pending" || latest.status === "rendering") && <button className="button button-secondary" disabled={!!busy} onClick={() => void cancelRender(latest)}>
              {busy === latest.id && <LoaderCircle className="spinner" size={16} />} <X size={15} /> Cancel render
            </button>}
            {latest.status === "failed" && <button className="button button-secondary" disabled={!!busy} onClick={() => void retry(latest)}>
              {busy === latest.id && <LoaderCircle className="spinner" size={16} />} Retry {latest.revision ? "revision" : "render"}
            </button>}
            {latest.status === "completed" && latest.publish_approved_at && latest.publish_status === "pending" &&
              <button className="button button-secondary" disabled={!!busy} onClick={() => void retry(latest, true)}>
                {busy === latest.id && <LoaderCircle className="spinner" size={16} />} Retry upload startup
              </button>}
            {latest.status === "completed" && !latest.youtube_url && <button className="text-button" onClick={() => reuse(latest)}>Reuse script</button>}
            {["completed", "failed"].includes(latest.status) && !promotionPending(latest) && !["completed", "skipped"].includes(latest.promotion_status ?? "") && <button type="button" className="button button-secondary delete-production"
              disabled={!!busy} aria-label={"Delete Studio video " + latest.title} onClick={() => setDeletingId(latest.id)}>
              <Trash2 size={15} /> Delete
            </button>}
          </div>
          {versions.length > 1 && <details className="queue-versions">
            <summary>Versions ({versions.length})</summary>
            <ul>{versions.map((version) => <li key={version.id}>
              <span>{version.revision ? "Scene " + version.revision.scene_number + " revision" : "Original"}
                {version.id === latest.id && " · Latest"} <small>{videoState(version).label}</small>
              </span>
              {version.status === "completed" && (version.video_url || version.youtube_url) && <button type="button" className="text-button" onClick={() => setPreviewId(version.id)}>
                {version.video_url ? "Preview" : "YouTube details"}
              </button>}
              {version.status === "completed" && (version.video_url || version.has_full_quality_master) && <button type="button" className="text-button" disabled={downloadingId === `${version.id}:review`} onClick={() => void downloadVideo(version, version.video_url ? "review" : "master")}>
                <Download size={14} /> Download
              </button>}
              {version.id !== latest.id && ["completed", "failed"].includes(version.status) && !promotionPending(version) && !["completed", "skipped"].includes(version.promotion_status ?? "") && <button type="button" className="text-button"
                disabled={!!busy} aria-label={"Delete version " + version.title} onClick={() => setDeletingId(version.id)}>
                <Trash2 size={14} /> Delete version
              </button>}
            </li>)}</ul>
          </details>}
        </li>;
      })}</ul>}
    {filtered.length > shown && <div className="queue-more"><button className="button button-secondary" onClick={() => setShown((count) => count + PAGE_SIZE)}>Show more videos</button></div>}
    {preview && previewGroup && <Preview key={preview.id} video={preview} close={() => setPreviewId(null)}
      latest={preview.id === previewGroup.latest.id}
      editable={preview.id === previewGroup.latest.id || (previewGroup.latest.status === "failed" && preview.id === previewGroup.playable?.id)}
      approve={(publishAt) => retry(preview, true, publishAt)} promote={() => void openPromotion(preview)}
      downloadVideo={downloadVideo} downloadingId={downloadingId}
      revise={(input) => revise(preview, input)}
      retryThumbnail={() => retryThumbnail(preview)} busy={busy !== null} feedback={feedback} />}
    {promotion && <PromotionDialog key={promotion.id} video={promotion} close={() => setPromotionId(null)} createShort={createShort} resolvePromotion={(action) => changePromotion(promotion, action)} busy={busy !== null} />}
    {deleting && <Modal titleId="delete-video-title" close={() => { if (!busy) setDeletingId(null); }} className="preview-dialog">
      <header className="dialog-header">
        <div><p>Permanent Studio deletion</p><h2 id="delete-video-title">Delete this video?</h2></div>
        <button className="icon-button" aria-label="Close deletion confirmation" disabled={!!busy} onClick={() => setDeletingId(null)}><X size={20} /></button>
      </header>
      <div className="preview-body">
        <p><strong>{deleting.title}</strong></p>
        <p className="review-note">The production record, saved MP4, thumbnail and private upload master will be deleted from Supabase. This cannot be undone.</p>
        {deleting.youtube_url && <p className="review-note">The uploaded YouTube video will NOT be deleted. Only its Studio record and stored copies are removed.</p>}
      </div>
      <footer className="dialog-footer">
        <div className="preview-actions">
          <button type="button" className="button button-secondary" disabled={!!busy} onClick={() => setDeletingId(null)}>Cancel</button>
          <button type="button" className="button button-danger" disabled={!!busy} onClick={async () => {
            if (await deleteVideo(deleting)) { setDeletingId(null); setPreviewId(null); setPromotionId(null); }
          }}>
            {busy === deleting.id ? <LoaderCircle className="spinner" size={16} /> : <Trash2 size={16} />}
            {busy === deleting.id ? "Removing media…" : "Delete permanently"}
          </button>
        </div>
      </footer>
    </Modal>}
  </section>;
}
