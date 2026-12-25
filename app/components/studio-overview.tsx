"use client";

import { useEffect, useState } from "react";
import { ChevronDown, Film, HardDrive, Workflow, Zap } from "lucide-react";
import { STUDIO_STORAGE_BUDGET_BYTES } from "../../src/lib/studio-limits";

export type StorageInfo = {
  buckets: { name: string; bytes: number; count: number; available: boolean; partial: boolean; error?: string }[];
  budget_bytes?: number;
  retention: { published_preview_hours: number; published_thumbnail_days: number };
  immediate_dispatch_available: boolean;
};

type Props = {
  quota?: { used: number; limit: number };
  storage: StorageInfo | null;
  storageLoading: boolean;
  error: boolean;
  busy: string | null;
  refreshStorage: () => void;
  cleanup: () => void;
  request?: <T>(path: string, init?: RequestInit) => Promise<T>;
};
type AiBudget = { monthly_committed_usd: number; remaining_safe_budget_usd: number; soft_warning_usd: number; estimated_remaining_videos?: { one_minute?: { eco_480p?: { count: number } }; ten_minute?: { eco_480p?: { count: number } } } };

const WORKFLOW = "https://github.com/lenchingozi2-web/yt-automation-agent/actions/workflows/nightly_research.yml";
const MIB = 1048576;
const bucketLabel: Record<string, string> = {
  renders: "Review videos", thumbnails: "Thumbnails", "studio-masters": "Private masters",
};

export function StudioOverview({ quota, storage, storageLoading, error, busy, refreshStorage, cleanup, request }: Props) {
  const [showStorage, setShowStorage] = useState(false);
  const availableBuckets = storage?.buckets.filter(bucket => bucket.available) ?? [];
  const bytes = availableBuckets.reduce((total, bucket) => total + bucket.bytes, 0);
  const incomplete = storage?.buckets.some(bucket => !bucket.available || bucket.partial || bucket.error) ?? false;
  const budget = storage?.budget_bytes ?? STUDIO_STORAGE_BUDGET_BYTES;
  const complete = !!storage && availableBuckets.length > 0 && !incomplete;
  const percent = Math.max(0, Math.min(100, Math.round(bytes / budget * 100)));
  const usedLabel = storageLoading && !storage ? "Checking…" : availableBuckets.length
    ? (incomplete ? "≥ " : "") + (bytes / MIB).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " MiB"
    : "Unavailable";
  const [aiBudget, setAiBudget] = useState<AiBudget | null>(null);
  useEffect(() => { if (request) void request<AiBudget>("/api/ai-budget").then(setAiBudget).catch(() => setAiBudget(null)); }, [request]);
  const r2Bytes = storage?.buckets.find((bucket) => /r2|cloudflare/i.test(bucket.name))?.bytes ?? 0;

  return (
    <section className="metrics" aria-label="Studio overview">
      <article className="metric">
        <div className="metric-label"><Workflow size={17} /> Daily research</div>
        <strong>Topics for selection</strong>
        <a href={WORKFLOW} target="_blank" rel="noreferrer">View runs on GitHub ↗</a>
      </article>
      <article className="metric">
        <div className="metric-label"><Film size={17} /> Today’s production</div>
        <strong>{quota ? `${quota.used} / ${quota.limit}` : error ? "Unavailable" : "—"}</strong>
        <p>Resets at midnight WAT</p>
      </article>
      <article className={"metric resource-modal" + (aiBudget && aiBudget.monthly_committed_usd >= aiBudget.soft_warning_usd ? " metric-warning" : "")}><div className="metric-label"><Zap size={17} /> Modal AI Free Credit</div><strong>${(aiBudget?.monthly_committed_usd ?? 0).toFixed(2)} / $26.50</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${Math.min(100, (aiBudget?.monthly_committed_usd ?? 0) / 26.5 * 100)}%` }} /></div><p>{aiBudget ? `$${aiBudget.remaining_safe_budget_usd.toFixed(2)} safe budget left · ~${aiBudget.estimated_remaining_videos?.one_minute?.eco_480p?.count ?? 0} 1-min / ${aiBudget.estimated_remaining_videos?.ten_minute?.eco_480p?.count ?? 0} 10-min Eco videos` : "Budget unavailable"}</p><small>$28 platform cap · $30 free credit</small></article>
      <article className="metric"><div className="metric-label"><HardDrive size={17} /> Supabase Media</div><strong>{usedLabel} / 900 MiB</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${percent}%` }} /></div><p>Review copies, thumbnails, and private masters</p></article>
      <article className="metric"><div className="metric-label"><HardDrive size={17} /> Cloudflare R2 Storage</div><strong>{(r2Bytes / 1_000_000_000).toFixed(2)} / 9.00 GB</strong><div className="storage-track"><div className="storage-fill" style={{ width: `${Math.min(100, r2Bytes / 9_000_000_000 * 100)}%` }} /></div><p>Custom clips, avatars, audio, and podcast sources</p></article>
      <article className="metric metric-storage">
        <div className="metric-label"><HardDrive size={17} /> Media storage</div>
        <div className="storage-usage"><strong>{usedLabel}</strong>{availableBuckets.length > 0 && <span>of {(budget / MIB).toFixed(0)} MiB</span>}</div>
        {complete && <>
          <div className="storage-track" role="progressbar" aria-label="Media storage used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
            <div className={percent >= 90 ? "storage-fill storage-fill-warning" : "storage-fill"} style={{ width: `${percent}%` }} />
          </div>
          <p>{Math.max(0, (budget - bytes) / MIB).toFixed(1)} MiB available</p>
        </>}
        {incomplete && <p role="status">Partial inventory</p>}
        <button type="button" className="text-button storage-toggle" aria-expanded={showStorage} aria-controls="storage-details"
          onClick={() => setShowStorage(value => !value)}>
          Storage details <ChevronDown aria-hidden="true" size={15} className={showStorage ? "storage-chevron-open" : ""} />
        </button>
      </article>
      <section className="metric storage-details" id="storage-details" hidden={!showStorage} aria-label="Storage details">
        {storage && <dl className="storage-breakdown">
          {storage.buckets.map(bucket => <div key={bucket.name}><dt>{bucketLabel[bucket.name] || bucket.name}</dt><dd>{bucket.available ? `${(bucket.bytes / MIB).toFixed(1)} MiB · ${bucket.count} files${bucket.partial ? " (partial)" : ""}` : "Unavailable"}</dd></div>)}
        </dl>}
        {incomplete && <p role="status">Some stored media could not be measured. Refresh to try again.</p>}
        <p>Uploaded MP4s and hidden masters are removed automatically. Only the script remains for optional promotion until you finish or skip. Unuploaded videos and thumbnails needing a retry are kept.</p>
        <div className="storage-actions">
          <button type="button" className="button button-secondary" disabled={storageLoading} onClick={refreshStorage}>
            {storageLoading ? "Checking storage…" : "Refresh usage"}
          </button>
          {storage?.immediate_dispatch_available && <button type="button" className="button button-secondary" disabled={!!busy} onClick={cleanup}>
            {busy === "cleanup" ? "Starting cleanup…" : "Clean uploaded media"}
          </button>}
        </div>
      </section>
    </section>
  );
}
