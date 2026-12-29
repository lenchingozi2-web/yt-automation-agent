"use client";

import { useState } from "react";
import { ChevronDown, Download, Film, HardDrive, LoaderCircle, Workflow, Zap } from "lucide-react";
import type { StudioVideo } from "../../src/lib/studio";
import type { DownloadVariant } from "../../src/lib/studio-download";
import { STUDIO_STORAGE_BUDGET_BYTES } from "../../src/lib/studio-limits";
import { JarvisPanel } from "./jarvis-panel";

export type StorageInfo = {
  buckets: { name: string; bytes: number; count: number; available: boolean; partial: boolean; error?: string }[];
  r2: { bytes: number; available: boolean; error?: string };
  budget_bytes?: number;
  retention: { published_preview_hours: number; published_thumbnail_days: number };
  immediate_dispatch_available: boolean;
};
export type AiBudget = { monthly_committed_usd: number; remaining_safe_budget_usd: number; soft_warning_usd: number; lipsync_per_speaking_minute_usd?: number; estimated_remaining_lipsync_minutes?: number; estimated_remaining_videos?: { one_minute?: { eco_480p?: { count: number } }; ten_minute?: { eco_480p?: { count: number } } } };
type Props = {
  quota?: { used: number; limit: number };
  storage: StorageInfo | null;
  storageLoading: boolean;
  error: boolean;
  busy: string | null;
  refreshStorage: () => void;
  cleanup: () => void;
  aiBudget: AiBudget | null;
  aiBudgetError?: string;
  videos?: StudioVideo[];
  downloadingId?: string | null;
  onDownload?: (video: StudioVideo, variant?: DownloadVariant) => void;
  request?: <T>(path: string, init?: RequestInit) => Promise<T>;
};
const WORKFLOW = "https://github.com/lenchingozi2-web/yt-automation-agent/actions/workflows/nightly_research.yml";
const MIB = 1048576;
const bucketLabel: Record<string, string> = { renders: "Review videos", thumbnails: "Thumbnails", "studio-masters": "Private masters" };

function modeTag(video: StudioVideo) {
  return video.ai_cinema_mode ? "AI Cinema" : video.podcast_mode ? "Podcast" : video.custom_creation ? "Custom" : "Auto";
}

export function StudioOverview({ quota, storage, storageLoading, error, busy, refreshStorage, cleanup, aiBudget, aiBudgetError, videos = [], downloadingId, onDownload, request }: Props) {
  const [showStorage, setShowStorage] = useState(false);
  const availableBuckets = storage?.buckets.filter(bucket => bucket.available) ?? [];
  const bytes = availableBuckets.reduce((total, bucket) => total + bucket.bytes, 0);
  const incomplete = storage?.buckets.some(bucket => !bucket.available || bucket.partial || bucket.error) ?? false;
  const budget = storage?.budget_bytes ?? STUDIO_STORAGE_BUDGET_BYTES;
  const percent = Math.max(0, Math.min(100, Math.round(bytes / budget * 100)));
  const usedLabel = storageLoading && !storage ? "Checking…" : availableBuckets.length ? (incomplete ? "≥ " : "") + (bytes / MIB).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " MiB" : "Unavailable";
  const r2Bytes = storage?.r2.available ? storage.r2.bytes : 0;
  const spend = aiBudget?.monthly_committed_usd ?? 0;
  const readyVideos = videos.filter((video) => video.status === "completed" && !!video.video_url).slice(0, 4);

  return <section className="overview-compact" aria-label="Studio overview">
    <div className="overview-summary">
      <article className="summary-card"><div className="metric-label"><Workflow size={16} /> Daily research</div><strong>Topics</strong><a href={WORKFLOW} target="_blank" rel="noreferrer">Runs ↗</a></article>
      <article className="summary-card"><div className="metric-label"><Film size={16} /> Today</div><strong>{quota ? `${quota.used} / ${quota.limit}` : error ? "Unavailable" : "—"}</strong><small>Resets 00:00 WAT</small></article>
    </div>
    {request && <JarvisPanel request={request} />}
    {readyVideos.length > 0 && onDownload && <section className="resources-panel panel" aria-labelledby="overview-ready-title">
      <h2 id="overview-ready-title">Ready to download</h2>
      {readyVideos.map((video) => {
        const isDownloading = downloadingId === `${video.id}:review` || downloadingId === `${video.id}:master`;
        return <article className="resource-row overview-download-row" key={video.id}>
          <div className="resource-name">
            <Film size={16} aria-hidden="true" />
            <span>
              <strong>{video.title}</strong>
              <small>{modeTag(video)} · {video.format}{video.has_full_quality_master ? " · Master & Review" : ""}</small>
            </span>
          </div>
          <div className="overview-download-actions">
            <button type="button" className="button button-secondary" disabled={isDownloading} onClick={() => onDownload(video, "review")}>
              {downloadingId === `${video.id}:review` ? <LoaderCircle size={14} className="spinner" /> : <Download size={14} />} Download
            </button>
            {video.has_full_quality_master && <button type="button" className="button button-quiet" disabled={isDownloading} onClick={() => onDownload(video, "master")}>
              {downloadingId === `${video.id}:master` ? <LoaderCircle size={14} className="spinner" /> : <Download size={14} />} Master
            </button>}
          </div>
        </article>;
      })}
    </section>}
    <section className="resources-panel panel" aria-labelledby="resources-title">
      <h2 id="resources-title">Resources</h2>
      <article className={"resource-row" + (aiBudget && spend >= aiBudget.soft_warning_usd ? " metric-warning" : "")}><div className="resource-name"><Zap size={16} /><span><strong>Modal AI Credit</strong><small>{aiBudget ? `$${aiBudget.remaining_safe_budget_usd.toFixed(2)} left · ~${aiBudget.estimated_remaining_videos?.one_minute?.eco_480p?.count ?? 0} 1m Eco${typeof aiBudget.estimated_remaining_lipsync_minutes === "number" ? ` · ~${aiBudget.estimated_remaining_lipsync_minutes}m lip-sync` : ""}` : aiBudgetError || "Loading budget…"}</small></span></div><div className="resource-value"><strong>{aiBudget ? `$${spend.toFixed(2)} / $26.50` : "Unavailable"}</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${aiBudget ? Math.min(100, spend / 26.5 * 100) : 0}%` }} /></div><small>Wan2.2 + MuseTalk · $28/$30 cap</small></div></article>
      <article className="resource-row"><div className="resource-name"><HardDrive size={16} /><span><strong>Supabase Media</strong><small>Review copies, thumbnails, and private masters</small></span></div><div className="resource-value"><strong>{usedLabel} / 900 MiB</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${percent}%` }} /></div><button type="button" className="text-button storage-toggle" aria-expanded={showStorage} aria-controls="storage-details" onClick={() => setShowStorage(value => !value)}>Storage details <ChevronDown aria-hidden="true" size={14} className={showStorage ? "storage-chevron-open" : ""} /></button></div></article>
      <section className="storage-details" id="storage-details" hidden={!showStorage} aria-label="Storage details">
        {storage && <dl className="storage-breakdown">{storage.buckets.map(bucket => <div key={bucket.name}><dt>{bucketLabel[bucket.name] || bucket.name}</dt><dd>{bucket.available ? `${(bucket.bytes / MIB).toFixed(1)} MiB · ${bucket.count} files${bucket.partial ? " (partial)" : ""}` : "Unavailable"}</dd></div>)}</dl>}
        {incomplete && <p role="status">Some stored media could not be measured. Refresh to try again.</p>}
        <p>Uploaded MP4s and hidden masters are removed automatically. Unuploaded videos and thumbnails needing a retry are kept.</p>
      </section>
      <article className="resource-row"><div className="resource-name"><HardDrive size={16} /><span><strong>Cloudflare R2</strong><small>Clips, avatars, audio, podcasts, renders</small></span></div><div className="resource-value"><strong>{storage?.r2.available ? `${(r2Bytes / 1_000_000_000).toFixed(2)} / 9.00 GB` : "Unavailable"}</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${storage?.r2.available ? Math.min(100, r2Bytes / 9_000_000_000 * 100) : 0}%` }} /></div>{storage?.r2.error && <small role="status">{storage.r2.error}</small>}</div></article>
    </section>
    <div className="overview-footer-actions" role="group" aria-label="Storage maintenance">
      <button type="button" className="button button-secondary" disabled={storageLoading} onClick={refreshStorage}>{storageLoading ? "Checking…" : "Refresh usage"}</button>
      {storage?.immediate_dispatch_available && <button type="button" className="button button-secondary" disabled={!!busy} onClick={cleanup}>{busy === "cleanup" ? "Cleaning…" : "Clean uploaded media"}</button>}
    </div>
  </section>;
}
