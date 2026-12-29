"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Archive, Check, Download, Film, Image as ImageIcon, LoaderCircle, Music, Pencil, Pin, RefreshCw, Search, Trash2, UploadCloud, X } from "lucide-react";
import type { R2Asset } from "@/src/lib/studio-r2";

type Snapshot = { used_bytes: number; cap_bytes: number; soft_threshold_bytes: number; assets: R2Asset[] };
const gb = (bytes: number) => (bytes / 1_073_741_824).toFixed(2);
const mb = (bytes: number) => (bytes / 1_000_000).toFixed(1);

function mediaIcon(mediaType: R2Asset["media_type"]) {
  if (mediaType === "image") return <ImageIcon size={14} aria-hidden="true" />;
  if (mediaType === "video") return <Film size={14} aria-hidden="true" />;
  if (mediaType === "audio") return <Music size={14} aria-hidden="true" />;
  return <Archive size={14} aria-hidden="true" />;
}

export function R2AssetManager({ request, onAssets, onCreatePodcast, onDownloadRender }: {
  request: <T,>(path: string, init?: RequestInit) => Promise<T>;
  onAssets?: (assets: R2Asset[]) => void;
  onCreatePodcast?: (asset: R2Asset) => void;
  onDownloadRender?: (asset: R2Asset) => Promise<void>;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [folder, setFolder] = useState("custom-clips");
  const [files, setFiles] = useState<File[]>([]);
  const [uploadLabel, setUploadLabel] = useState("");
  const [uploadTags, setUploadTags] = useState("");
  const [uploadNotes, setUploadNotes] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editLabel, setEditLabel] = useState("");
  const [editTags, setEditTags] = useState("");
  const [editNotes, setEditNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [migrationMissing, setMigrationMissing] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const result = await request<Snapshot>("/api/r2-assets");
      setSnapshot(result);
      onAssets?.(result.assets || []);
      setError("");
      setMigrationMissing(false);
    } catch (e) {
      const msg = e instanceof Error ? e.message : "R2 inventory is unavailable.";
      setMigrationMissing(/r2_assets|migration|schema/i.test(msg));
      setError(msg);
    }
  }, [request, onAssets]);

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh(); }, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);

  async function upload(event: React.FormEvent) {
    event.preventDefault();
    if (!files.length) return;
    setBusy(true);
    setMessage("");
    setError("");
    try {
      let uploadedCount = 0;
      const trimmedLabel = uploadLabel.trim();
      for (const [index, file] of files.entries()) {
        setMessage(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        const body = new FormData();
        body.set("file", file);
        body.set("folder", folder);
        body.set("filename", file.name);
        const computedLabel = trimmedLabel
          ? (files.length > 1 ? `${trimmedLabel} (${index + 1})` : trimmedLabel)
          : file.name;
        body.set("label", computedLabel);
        body.set("display_name", computedLabel);
        if (uploadTags.trim()) body.set("tags", uploadTags.trim());
        if (uploadNotes.trim()) body.set("notes", uploadNotes.trim());
        const result = await request<{ asset?: R2Asset }>("/api/r2-assets", { method: "POST", body });
        uploadedCount += 1;
        if (folder === "podcasts" && result.asset) onCreatePodcast?.(result.asset);
      }
      setFiles([]);
      setUploadLabel("");
      setUploadTags("");
      setUploadNotes("");
      setMessage(uploadedCount === 1
        ? (folder === "podcasts" ? "Uploaded to R2. Your podcast is ready to create." : "Uploaded to R2 with metadata saved.")
        : `${uploadedCount} files uploaded to R2.`);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Upload failed.");
    } finally {
      setBusy(false);
    }
  }

  async function mutate(asset: R2Asset, action: "pin" | "delete", pinned?: boolean) {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const result = await request<{ message: string }>("/api/r2-assets", {
        method: "POST",
        body: JSON.stringify({ action, id: asset.id, pinned }),
      });
      setMessage(result.message);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Asset action failed.");
    } finally {
      setBusy(false);
    }
  }

  function startEdit(asset: R2Asset) {
    setEditingKey(asset.key || asset.file_key);
    setEditLabel(asset.label || asset.display_name || asset.filename);
    setEditTags((asset.tags || []).join(", "));
    setEditNotes(asset.notes || "");
    setError("");
  }

  async function saveEdit(asset: R2Asset) {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const result = await request<{ ok: true; asset: R2Asset; message: string }>("/api/r2-assets", {
        method: "PATCH",
        body: JSON.stringify({
          id: asset.id || undefined,
          key: asset.key || asset.file_key,
          size_bytes: asset.size_bytes,
          label: editLabel,
          tags: editTags,
          notes: editNotes,
        }),
      });
      setEditingKey(null);
      setMessage(result.message || "Asset metadata saved.");
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save asset metadata.");
    } finally {
      setBusy(false);
    }
  }

  const warnings = snapshot?.assets.filter((asset) => !!asset.eviction_warning_at && asset.status === "active") || [];
  const folderAssets = useMemo(
    () => (snapshot?.assets || []).filter((asset) => asset.folder === folder),
    [snapshot, folder],
  );
  const visibleAssets = useMemo(() => {
    const terms = searchQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return folderAssets;
    return folderAssets.filter((asset) => {
      const haystack = [asset.label, asset.display_name, asset.filename, asset.notes || "", ...(asset.tags || [])].join(" ").toLowerCase();
      return terms.every((term) => haystack.includes(term));
    });
  }, [folderAssets, searchQuery]);

  const migrationSql = "create table if not exists public.r2_assets (id uuid primary key default gen_random_uuid(), file_key text not null unique, folder text not null check (folder in ('avatars','audio-library','custom-clips','podcasts','renders')), display_name text not null, tags text[] not null default '{}', notes text not null default '', size_bytes bigint not null check (size_bytes >= 0), created_at timestamptz not null default now(), last_used_at timestamptz, use_count bigint not null default 0, is_pinned boolean not null default false, status text not null default 'active', eviction_warning_at timestamptz); alter table public.r2_assets add column if not exists notes text not null default ''; alter table public.r2_assets enable row level security;";

  return <section className="panel r2-manager" aria-labelledby="r2-title">
    <div className="section-heading">
      <div className="section-icon"><Archive size={20} /></div>
      <div>
        <h2 id="r2-title">Assets · R2</h2>
        <p>{snapshot ? `${gb(snapshot.used_bytes)} / 9.00 GB used` : "R2 asset inventory"} {snapshot && <span className="r2-meter"><span style={{ width: `${Math.min(100, snapshot.used_bytes / snapshot.cap_bytes * 100)}%` }} /></span>}</p>
        <small className="storage-caption">7.5 GB cleanup warning · 8.0 GB eviction target · protected avatars and audio-library assets excluded</small>
      </div>
      <button className="icon-button" type="button" aria-label="Refresh R2 assets" onClick={() => void refresh()}><RefreshCw size={17} /></button>
    </div>
    {migrationMissing && <div className="r2-setup"><strong>R2 inventory setup needed</strong><p>The R2 bucket can still be configured, but Supabase needs the <code>r2_assets</code> inventory table before Studio can track labels, tags, pins, sizes, and cleanup safely.</p><button type="button" className="button button-secondary" onClick={() => void navigator.clipboard?.writeText(migrationSql)}>Copy r2_assets SQL</button></div>}
    <form className="r2-upload" onSubmit={(event) => void upload(event)}>
      <fieldset className="folder-picker">
        <legend>Asset folder</legend>
        <div className="folder-chips" role="group" aria-label="Asset folder">
          {[["custom-clips", "Clips"], ["avatars", "Avatars"], ["audio-library", "Audio"], ["podcasts", "Podcasts"], ["renders", "Renders"]].map(([value, label]) => (
            <button type="button" key={value} aria-pressed={folder === value} onClick={() => { setFolder(value); setFiles([]); setEditingKey(null); }}>{label}</button>
          ))}
        </div>
      </fieldset>
      {folder !== "renders" && <>
        <div className="upload-card">
          <span className="upload-card-label">{folder === "podcasts" ? "Podcast source" : folder === "audio-library" ? "Custom-video background audio" : "Studio asset"}</span>
          <label className="upload-picker" htmlFor="r2-file">
            <UploadCloud size={18} />
            <span>{files.length ? files.length === 1 ? files[0].name : `${files.length} files selected` : folder === "podcasts" ? "Choose podcast audio" : folder === "audio-library" ? "Choose background music or sound" : "Choose image, avatar, or clip"}</span>
            <small>{files.length ? files.length === 1 ? `${(files[0].size / 1_000_000).toFixed(1)} MB` : `${(files.reduce((total, file) => total + file.size, 0) / 1_000_000).toFixed(1)} MB total` : folder === "custom-clips" ? "Select multiple images or videos for batch upload" : folder === "audio-library" ? "Select this track in Scene Editor; it plays under the narration" : folder === "podcasts" ? "Podcast Studio source track; not background music" : "Private upload to Cloudflare R2"}</small>
          </label>
          <input id="r2-file" className="visually-hidden" type="file" multiple={folder === "custom-clips"} required accept={folder === "podcasts" || folder === "audio-library" ? "audio/*,.mp3,.wav,.m4a,.aac,.flac" : undefined} onChange={(event) => setFiles(Array.from(event.target.files || []))} />
        </div>
        {files.length > 0 && <div className="r2-upload-meta">
          <label>Label <small>Optional</small><input maxLength={120} value={uploadLabel} placeholder={files.length === 1 ? files[0].name : "e.g. Hospital Ward Intro"} onChange={(event) => setUploadLabel(event.target.value)} /></label>
          <label>Tags <small>Comma-separated</small><input maxLength={240} value={uploadTags} placeholder="doctor, clinic, intro" onChange={(event) => setUploadTags(event.target.value)} /></label>
          <label className="r2-upload-notes">Notes <small>Optional mood/context</small><input maxLength={300} value={uploadNotes} placeholder="Wide establishing shot with warm daylight" onChange={(event) => setUploadNotes(event.target.value)} /></label>
          <button className="button button-primary" disabled={busy}><UploadCloud size={16} /> {busy ? <LoaderCircle className="spinner" size={16} /> : files.length > 1 ? `Upload ${files.length} assets` : "Upload asset"}</button>
        </div>}
      </>}
    </form>
    {snapshot && snapshot.used_bytes >= snapshot.soft_threshold_bytes && <p className="r2-notice">Soft threshold reached. Unpinned custom clips are marked for cleanup; Tier 0 assets are never auto-deleted.</p>}
    {!!warnings.length && <details className="r2-cleanup" open><summary>Scheduled for Cleanup ({warnings.length})</summary><ul>{warnings.map((asset) => <li key={asset.id || asset.file_key}><div><strong>{asset.label || asset.display_name}</strong><small>{asset.filename || asset.file_key} · {mb(asset.size_bytes)} MB</small></div><button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", true)}><Pin size={15} /> Pin to Keep</button><button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={15} /> Delete Now</button></li>)}</ul></details>}
    <div className="r2-list">
      <div className="r2-list-header">
        <div>
          <strong>Asset library</strong>
          <p className="storage-caption">{visibleAssets.length}{searchQuery.trim() ? ` of ${folderAssets.length}` : ""} {folder === "podcasts" ? "podcast sources" : folder === "renders" ? "rendered videos" : "files"} · {folder === "renders" ? "tap Download to save rendered MP4s directly to your device" : "labels & tags power Custom Video auto-matching"}</p>
        </div>
        <label className="queue-search r2-search" aria-label="Search assets">
          <Search size={15} aria-hidden="true" />
          <input type="search" value={searchQuery} placeholder="Search label, tags, filename…" onChange={(event) => setSearchQuery(event.target.value)} />
        </label>
      </div>
      <div className="asset-grid">
        {visibleAssets.map((asset) => {
          const key = asset.key || asset.file_key;
          const isEditing = editingKey === key;
          const label = asset.label || asset.display_name || asset.filename;
          const isDownloadableRender = asset.folder === "renders" && /^renders\/[A-Za-z0-9._-]+\.mp4$/i.test(key);
          return <article className="asset-card" key={key}>
            <div className="asset-card-head">
              <span className="asset-folder">{mediaIcon(asset.media_type)} {asset.media_type}</span>
              <small>{mb(asset.size_bytes)} MB</small>
            </div>
            {isEditing ? <div className="asset-inline-edit">
              <label>Label<input maxLength={120} value={editLabel} onChange={(event) => setEditLabel(event.target.value)} placeholder={asset.filename} /></label>
              <label>Tags <small>Comma-separated</small><input maxLength={240} value={editTags} onChange={(event) => setEditTags(event.target.value)} placeholder="doctor, clinic, intro" /></label>
              <label>Notes <small>Optional</small><input maxLength={300} value={editNotes} onChange={(event) => setEditNotes(event.target.value)} placeholder="Short description or mood" /></label>
              <div className="asset-card-actions">
                <button type="button" className="button button-primary" disabled={busy} onClick={() => void saveEdit(asset)}><Check size={14} /> Save</button>
                <button type="button" className="button button-quiet" disabled={busy} onClick={() => setEditingKey(null)}><X size={14} /> Cancel</button>
              </div>
            </div> : <>
              <strong title={label}>{label}</strong>
              {asset.filename && asset.filename !== label && <small className="asset-filename" title={asset.filename}>{asset.filename}</small>}
              {!!asset.tags?.length && <div className="asset-tags" aria-label="Asset tags">{asset.tags.slice(0, 6).map((tag) => <span className="asset-tag-pill" key={tag}>{tag}</span>)}{asset.tags.length > 6 && <span className="asset-tag-pill">+{asset.tags.length - 6}</span>}</div>}
              {asset.notes && <p className="asset-notes">{asset.notes}</p>}
              {asset.folder === "podcasts" && <button type="button" className="button button-primary" disabled={busy} onClick={() => onCreatePodcast?.(asset)}>Create Podcast Video <UploadCloud size={14} /></button>}
              <div className="asset-card-actions">
                {isDownloadableRender && onDownloadRender && <button type="button" className="button button-secondary" disabled={busy} onClick={() => void onDownloadRender(asset)}><Download size={14} /> Download</button>}
                {asset.folder !== "renders" && <button type="button" className="button button-quiet" disabled={busy} onClick={() => startEdit(asset)}><Pencil size={14} /> Edit</button>}
                {asset.id && asset.status !== "untracked" && asset.folder === "custom-clips" && <button type="button" className="button button-quiet" disabled={busy} onClick={() => void mutate(asset, "pin", !asset.is_pinned)}><Pin size={14} /> {asset.is_pinned ? "Unpin" : "Protect"}</button>}
                {asset.id && asset.status !== "untracked" && !asset.is_pinned && !["avatars", "audio-library"].includes(asset.folder) && <button type="button" className="button button-quiet danger" disabled={busy} onClick={() => void mutate(asset, "delete")}><Trash2 size={14} /> Delete</button>}
              </div>
            </>}
          </article>;
        })}
      </div>
      {snapshot && !visibleAssets.length && <p className="queue-empty">{searchQuery.trim() ? `No assets in ${folder} match "${searchQuery.trim()}".` : `No assets in ${folder}. Upload one above or choose another folder.`}</p>}
    </div>
    {message && <p className="r2-success" role="status">{message}</p>}
    {error && <p className="queue-warning" role="alert">{error}</p>}
  </section>;
}
