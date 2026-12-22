"use client";
import { useCallback, useEffect, useState } from "react";
import { Archive, LoaderCircle, Pin, RefreshCw, Trash2, UploadCloud } from "lucide-react";

type Asset = { id: string; file_key: string; folder: string; display_name: string; tags?: string[]; size_bytes: number; is_pinned?: boolean; status: string; eviction_warning_at?: string | null; last_used_at?: string | null; use_count?: number };
type Snapshot = { used_bytes: number; cap_bytes: number; soft_threshold_bytes: number; assets: Asset[] };
const gb = (bytes: number) => (bytes / 1_073_741_824).toFixed(2);
const mb = (bytes: number) => (bytes / 1_000_000).toFixed(1);

export function R2AssetManager({ request, onAssets, onCreatePodcast }: { request: <T,>(path: string, init?: RequestInit) => Promise<T>; onAssets?: (assets: Asset[]) => void; onCreatePodcast?: (asset: Asset) => void }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [folder, setFolder] = useState("custom-clips");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [migrationMissing, setMigrationMissing] = useState(false);
  const refresh = useCallback(async () => {
    try { const result = await request<Snapshot>("/api/r2-assets"); setSnapshot(result); onAssets?.(result.assets || []); setError(""); setMigrationMissing(false); }
    catch (e) { const message = e instanceof Error ? e.message : "R2 inventory is unavailable."; setMigrationMissing(/r2_assets|migration|schema/i.test(message)); setError(message); }
  }, [request, onAssets]);
  useEffect(() => { const timer = window.setTimeout(() => { void refresh(); }, 0); return () => window.clearTimeout(timer); }, [refresh]);
  async function upload(event: React.FormEvent) {
    event.preventDefault(); if (!files.length) return;
    setBusy(true); setMessage(""); setError("");
    try {
      let uploadedCount = 0;
      for (const [index, file] of files.entries()) {
        setMessage(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        const body = new FormData(); body.set("file", file); body.set("folder", folder); body.set("display_name", file.name);
        const result = await request<{ asset?: Asset }>("/api/r2-assets", { method: "POST", body });
        uploadedCount += 1;
        if (folder === "podcasts" && result.asset) onCreatePodcast?.(result.asset);
      }
      setFiles([]);
      setMessage(uploadedCount === 1 ? "Uploaded to R2. Your podcast is ready to create." : `${uploadedCount} files uploaded to R2.`);
      await refresh();
    } catch (e) { setError(e instanceof Error ? e.message : "Upload failed."); }
    finally { setBusy(false); }
  }
  async function mutate(asset: Asset, action: "pin" | "delete", pinned?: boolean) {
    setBusy(true); setMessage(""); setError("");
    try { const result = await request<{message:string}>("/api/r2-assets", { method: "POST", body: JSON.stringify({ action, id: asset.id, pinned }) }); setMessage(result.message); await refresh(); }
    catch (e) { setError(e instanceof Error ? e.message : "Asset action failed."); }
    finally { setBusy(false); }
  }
  const warnings = snapshot?.assets.filter((asset) => !!asset.eviction_warning_at && asset.status === "active") || [];
  const visibleAssets = snapshot?.assets.filter((asset) => asset.folder === folder) || [];
  const migrationSql = "create table if not exists public.r2_assets (id uuid primary key default gen_random_uuid(), file_key text not null unique, folder text not null check (folder in ('avatars','audio-library','custom-clips','podcasts','renders')), display_name text not null, tags text[] not null default '{}', size_bytes bigint not null check (size_bytes >= 0), created_at timestamptz not null default now(), last_used_at timestamptz, use_count bigint not null default 0, is_pinned boolean not null default false, status text not null default 'active', eviction_warning_at timestamptz); alter table public.r2_assets enable row level security;";
  return <section className="panel r2-manager" aria-labelledby="r2-title">
    <div className="section-heading"><div className="section-icon"><Archive size={20} /></div><div><h2 id="r2-title">Assets · R2</h2><p>{snapshot ? `${gb(snapshot.used_bytes)} / 9.00 GB used` : "R2 asset inventory"} {snapshot && <span className="r2-meter"><span style={{ width: `${Math.min(100, snapshot.used_bytes / snapshot.cap_bytes * 100)}%` }} /></span>}</p><small className="storage-caption">7.5 GB cleanup warning · 8.0 GB eviction target · protected avatars and audio-library assets excluded</small></div><button className="icon-button" type="button" aria-label="Refresh R2 assets" onClick={() => void refresh()}><RefreshCw size={17} /></button></div>
    {migrationMissing && <div className="r2-setup"><strong>R2 inventory setup needed</strong><p>The R2 bucket can still be configured, but Supabase needs the <code>r2_assets</code> inventory table before Studio can track pins, sizes, and cleanup safely.</p><button type="button" className="button button-secondary" onClick={() => void navigator.clipboard?.writeText(migrationSql)}>Copy r2_assets SQL</button></div>}
    <form className="r2-upload" onSubmit={(event) => void upload(event)}>
      <fieldset className="folder-picker"><legend>Asset folder</legend><div className="folder-chips" role="group" aria-label="Asset folder">
        {[['custom-clips', 'Custom Clips'], ['avatars', 'Avatars'], ['audio-library', 'Audio Library'], ['podcasts', 'Podcasts']].map(([value, label]) => <button type="button" key={value} aria-pressed={folder === value} onClick={() => { setFolder(value); setFiles([]); }}>{label}</button>)}
      </div></fieldset>
      <div className="upload-card"><span className="upload-card-label">{folder === "podcasts" ? "Podcast source" : folder === "audio-library" ? "Custom-video background audio" : "Studio asset"}</span><label className="upload-picker" htmlFor="r2-file"><UploadCloud size={18} /><span>{files.length ? files.length === 1 ? files[0].name : `${files.length} files selected` : folder === "podcasts" ? "Choose podcast audio" : folder === "audio-library" ? "Choose background music or sound" : "Choose image, avatar, or clip"}</span><small>{files.length ? files.length === 1 ? `${(files[0].size / 1_000_000).toFixed(1)} MB` : `${(files.reduce((total, file) => total + file.size, 0) / 1_000_000).toFixed(1)} MB total` : folder === "custom-clips" ? "Select multiple images or videos for batch upload" : folder === "audio-library" ? "Select this track in Scene Editor; it plays under the narration" : folder === "podcasts" ? "Podcast Studio source track; not background music" : "Private upload to Cloudflare R2"}</small></label><input id="r2-file" className="visually-hidden" type="file" multiple={folder === "custom-clips"} required accept={folder === "podcasts" || folder === "audio-library" ? "audio/*,.mp3,.wav,.m4a,.aac,.flac" : undefined} onChange={(event) => setFiles(Array.from(event.target.files || []))} /></div>
      <button className="button button-secondary" disabled={busy || !files.length}><UploadCloud size={16} /> {busy ? <LoaderCircle className="spinner" size={16} /> : files.length > 1 ? `Upload ${files.length} assets` : "Upload asset"}</button>
    </form>
    {snapshot && snapshot.used_bytes >= snapshot.soft_threshold_bytes && <p className="r2-notice">Soft threshold reached. Unpinned custom clips are marked for cleanup; Tier 0 assets are never auto-deleted.</p>}
    {!!warnings.length && <details className="r2-cleanup" open><summary>Scheduled for Cleanup ({warnings.length})</summary><ul>{warnings.map((asset) => <li key={asset.id}><div><strong>{asset.display_name}</strong><small>{asset.file_key} · {mb(asset.size_bytes)} MB</small></div><button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", true)}><Pin size={15} /> Pin to Keep</button><button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={15} /> Delete Now</button></li>)}</ul></details>}
    <div className="r2-list"><div className="section-heading"><div><strong>Asset library</strong><p className="storage-caption">{visibleAssets.length} {folder === "podcasts" ? "podcast sources" : "files"} · tap an asset to use, protect, or remove it</p></div></div><div className="asset-grid">{visibleAssets.map((asset) => <article className="asset-card" key={asset.file_key}><span className="asset-folder">{asset.folder}</span><strong title={asset.display_name}>{asset.display_name}</strong><small>{mb(asset.size_bytes)} MB · {asset.status}</small>{asset.folder === "podcasts" && <button type="button" className="button button-primary" disabled={busy} onClick={() => onCreatePodcast?.(asset)}>Create Podcast Video <UploadCloud size={14} /></button>}{asset.id && asset.status !== "untracked" && <div className="asset-card-actions">{asset.folder === "custom-clips" && <button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", !asset.is_pinned)}><Pin size={14} /> {asset.is_pinned ? "Unpin" : "Protect"}</button>}{!asset.is_pinned && !["avatars", "audio-library"].includes(asset.folder) && <button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={14} /> Delete</button>}</div>}</article>)}</div>{snapshot && !visibleAssets.length && <p className="queue-empty">No assets in {folder}. Upload one above or choose another folder.</p>}</div>
    {message && <p className="r2-success" role="status">{message}</p>}{error && <p className="queue-warning" role="alert">{error}</p>}
  </section>;
}
