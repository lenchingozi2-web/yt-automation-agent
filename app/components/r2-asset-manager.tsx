"use client";
import { useCallback, useEffect, useState } from "react";
import { Archive, LoaderCircle, Pin, RefreshCw, Trash2, UploadCloud } from "lucide-react";

type Asset = { id: string; file_key: string; folder: string; display_name: string; tags?: string[]; size_bytes: number; is_pinned?: boolean; status: string; eviction_warning_at?: string | null; last_used_at?: string | null; use_count?: number };
type Snapshot = { used_bytes: number; cap_bytes: number; soft_threshold_bytes: number; assets: Asset[] };
const gb = (bytes: number) => (bytes / 1_073_741_824).toFixed(2);
const mb = (bytes: number) => (bytes / 1_000_000).toFixed(1);

export function R2AssetManager({ request, onAssets }: { request: <T,>(path: string, init?: RequestInit) => Promise<T>; onAssets?: (assets: Asset[]) => void }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [folder, setFolder] = useState("custom-clips");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try { const result = await request<Snapshot>("/api/r2-assets"); setSnapshot(result); onAssets?.(result.assets || []); setError(""); }
    catch (e) { setError(e instanceof Error ? e.message : "R2 inventory is unavailable."); }
  }, [request, onAssets]);
  useEffect(() => { const timer = window.setTimeout(() => { void refresh(); }, 0); return () => window.clearTimeout(timer); }, [refresh]);
  async function upload(event: React.FormEvent) {
    event.preventDefault(); if (!file) return;
    setBusy(true); setMessage(""); setError("");
    try {
      const body = new FormData(); body.set("file", file); body.set("folder", folder); body.set("display_name", file.name);
      await request("/api/r2-assets", { method: "POST", body }); setFile(null); setMessage("Uploaded to R2."); await refresh();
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
  return <section className="panel r2-manager" aria-labelledby="r2-title">
    <div className="section-heading"><div className="section-icon"><Archive size={20} /></div><div><h2 id="r2-title">Assets · R2</h2><p>{snapshot ? `${gb(snapshot.used_bytes)} / 9.00 GB used` : "R2 asset inventory"} {snapshot && <span className="r2-meter"><span style={{ width: `${Math.min(100, snapshot.used_bytes / snapshot.cap_bytes * 100)}%` }} /></span>}</p><small className="storage-caption">7.5 GB cleanup warning · 8.0 GB eviction target · protected avatars and audio-library assets excluded</small></div><button className="icon-button" type="button" aria-label="Refresh R2 assets" onClick={() => void refresh()}><RefreshCw size={17} /></button></div>
    <form className="r2-upload" onSubmit={(event) => void upload(event)}>
      <label>R2 folder<select value={folder} onChange={(event) => { setFolder(event.target.value); setFile(null); }}><option value="custom-clips">custom-clips</option><option value="audio-library">audio-library (protected)</option><option value="avatars">avatars (protected)</option><option value="podcasts">podcasts (deleted after completed render)</option></select></label>
      <div className="upload-card"><span className="upload-card-label">{folder === "podcasts" ? "Podcast audio" : "Studio asset"}</span><label className="upload-picker" htmlFor="r2-file"><UploadCloud size={18} /><span>{file ? file.name : folder === "podcasts" ? "Choose MP3, WAV, or M4A" : "Choose image, audio, avatar, or clip"}</span><small>{file ? `${(file.size / 1_000_000).toFixed(1)} MB` : "Private upload to Cloudflare R2"}</small></label><input id="r2-file" className="visually-hidden" type="file" required accept={folder === "podcasts" ? "audio/mpeg,audio/wav,audio/x-wav,audio/mp4,audio/x-m4a,.mp3,.wav,.m4a,.aac,.flac" : undefined} onChange={(event) => setFile(event.target.files?.[0] || null)} /></div>
      <button className="button button-secondary" disabled={busy || !file}><UploadCloud size={16} /> {busy ? <LoaderCircle className="spinner" size={16} /> : "Upload asset"}</button>
    </form>
    {snapshot && snapshot.used_bytes >= snapshot.soft_threshold_bytes && <p className="r2-notice">Soft threshold reached. Unpinned custom clips are marked for cleanup; Tier 0 assets are never auto-deleted.</p>}
    {!!warnings.length && <details className="r2-cleanup" open><summary>Scheduled for Cleanup ({warnings.length})</summary><ul>{warnings.map((asset) => <li key={asset.id}><div><strong>{asset.display_name}</strong><small>{asset.file_key} · {mb(asset.size_bytes)} MB</small></div><button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", true)}><Pin size={15} /> Pin to Keep</button><button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={15} /> Delete Now</button></li>)}</ul></details>}
    <details className="r2-list"><summary>Browse assets ({snapshot?.assets.length || 0})</summary><ul>{snapshot?.assets.map((asset) => <li key={asset.file_key}><div><strong>{asset.display_name}</strong><small>{asset.file_key} · {mb(asset.size_bytes)} MB · {asset.status}</small></div>{asset.id && asset.status !== "untracked" && <>{asset.folder === "custom-clips" && <button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", !asset.is_pinned)}>{asset.is_pinned ? "Unpin" : "Pin"}</button>}{!asset.is_pinned && !["avatars", "audio-library"].includes(asset.folder) && <button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={15} /> Delete</button>}</>}</li>)}</ul></details>
    {message && <p className="r2-success" role="status">{message}</p>}{error && <p className="queue-warning" role="alert">{error}</p>}
  </section>;
}
