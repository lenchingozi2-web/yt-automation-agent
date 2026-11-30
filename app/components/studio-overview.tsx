"use client";

import { useState } from "react";
import { ChevronDown, Film, HardDrive, Workflow } from "lucide-react";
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
};

const WORKFLOW = "https://github.com/lenchingozi2-web/yt-automation-agent/actions/workflows/nightly_research.yml";
const MIB = 1048576;
const bucketLabel: Record<string, string> = {
  renders: "Review videos", thumbnails: "Thumbnails", "studio-masters": "Private masters",
};

export function StudioOverview({ quota, storage, storageLoading, error, busy, refreshStorage, cleanup }: Props) {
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
