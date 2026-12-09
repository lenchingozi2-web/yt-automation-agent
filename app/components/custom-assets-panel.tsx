"use client";

import { type ChangeEvent, useState } from "react";
import { ChevronDown, Film, HardDrive, Image as ImageIcon, LoaderCircle, Trash2, Upload, Volume2 } from "lucide-react";
import { getSupabaseClient } from "@/src/lib/supabase";
import { R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES, type CustomAssetKind } from "@/src/lib/studio-limits";
import { toSafeMessage } from "@/src/lib/studio";
import { Notice, type Feedback } from "./studio-shell";

export type R2AssetItem = {
  key: string;
  name: string;
  kind: CustomAssetKind;
  size: number;
  lastModified: string;
  tags: string[];
};

export type R2UsageInfo = {
  usedBytes: number;
  limitBytes: number;
  remainingBytes: number;
  percent: number;
  count: number;
};

export type R2AssetsResponse = {
  ok: boolean;
  configured?: boolean;
  assets: R2AssetItem[];
  usage: R2UsageInfo;
};

const ACCEPT_BY_KIND: Record<CustomAssetKind, string> = {
  image: ".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp",
  video: ".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm",
  sfx: ".mp3,.wav,.ogg,.m4a,audio/mpeg,audio/wav,audio/ogg,audio/mp4",
};

const KIND_LABEL: Record<CustomAssetKind, string> = {
  image: "Images",
  video: "Short clips",
  sfx: "Sound effects",
};

function formatBytes(bytes: number): string {
  if (bytes >= 1_000_000_000) return `${(bytes / 1_000_000_000).toFixed(2)} GB`;
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes >= 1_000) return `${(bytes / 1_000).toFixed(0)} KB`;
  return `${bytes} B`;
}

export function CustomAssetsPanel({
  data,
  loading,
  refresh,
}: {
  data: R2AssetsResponse | null;
  loading: boolean;
  refresh: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<CustomAssetKind>("image");
  const [filter, setFilter] = useState<CustomAssetKind | "all">("all");
  const [tags, setTags] = useState("");
  const [uploading, setUploading] = useState(false);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const usage = data?.usage ?? {
    usedBytes: 0,
    limitBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
    remainingBytes: R2_CUSTOM_ASSETS_HARD_LIMIT_BYTES,
    percent: 0,
    count: 0,
  };
  const assets = (data?.assets ?? []).filter((item) => filter === "all" || item.kind === filter);
  const atHardCap = usage.usedBytes >= usage.limitBytes;

  async function authToken(): Promise<string> {
    const { data: sessionData } = await getSupabaseClient()!.auth.getSession();
    if (!sessionData.session?.access_token) throw new Error("Your session ended. Sign in again.");
    return sessionData.session.access_token;
  }

  async function handleFiles(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length || uploading) return;

    setUploading(true);
    setFeedback(null);
    try {
      const totalIncoming = files.reduce((sum, f) => sum + f.size, 0);
      if (usage.usedBytes + totalIncoming > usage.limitBytes) {
        throw new Error(
          `Upload blocked: ${formatBytes(totalIncoming)} would exceed the ${(usage.limitBytes / 1_000_000_000).toFixed(1)} GB R2 free-tier safety cap.`
        );
      }
      const token = await authToken();
      let uploaded = 0;

      for (const file of files) {
        const presignRes = await fetch("/api/assets", {
          method: "POST",
          cache: "no-store",
          headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
          body: JSON.stringify({
            kind,
            filename: file.name,
            sizeBytes: file.size,
            contentType: file.type || "application/octet-stream",
            tags,
          }),
        });
        const presignJson = await presignRes.json().catch(() => null) as { ok?: boolean; uploadUrl?: string; error?: string } | null;
        if (!presignRes.ok || !presignJson?.ok || !presignJson.uploadUrl) {
          throw new Error(presignJson?.error || "Could not prepare R2 upload.");
        }

        let putOk = false;
        try {
          const putRes = await fetch(presignJson.uploadUrl, {
            method: "PUT",
            headers: { "Content-Type": file.type || "application/octet-stream" },
            body: file,
          });
          putOk = putRes.ok;
        } catch {
          putOk = false;
        }

        if (!putOk) {
          const form = new FormData();
          form.append("kind", kind);
          form.append("tags", tags);
          form.append("file", file);
          const proxyRes = await fetch("/api/assets", {
            method: "POST",
            cache: "no-store",
            headers: { Authorization: "Bearer " + token },
            body: form,
          });
          const proxyJson = await proxyRes.json().catch(() => null) as { ok?: boolean; error?: string } | null;
          if (!proxyRes.ok || !proxyJson?.ok) {
            throw new Error(proxyJson?.error || `Failed to upload ${file.name} to R2.`);
          }
        }
        uploaded++;
      }

      await refresh();
      setFeedback({ kind: "success", message: `Uploaded ${uploaded} ${uploaded === 1 ? "file" : "files"} to Cloudflare R2.` });
    } catch (error) {
      setFeedback({ kind: "error", message: toSafeMessage(error, "Custom asset upload failed.") });
    } finally {
      setUploading(false);
    }
  }

  async function removeAsset(key: string) {
    if (deletingKey) return;
    setDeletingKey(key);
    setFeedback(null);
    try {
      const token = await authToken();
      const res = await fetch("/api/assets?key=" + encodeURIComponent(key), {
        method: "DELETE",
        cache: "no-store",
        headers: { Authorization: "Bearer " + token },
      });
      const json = await res.json().catch(() => null) as { ok?: boolean; error?: string } | null;
      if (!res.ok || !json?.ok) throw new Error(json?.error || "Could not delete R2 asset.");
      await refresh();
      setFeedback({ kind: "success", message: "Asset removed from R2." });
    } catch (error) {
      setFeedback({ kind: "error", message: toSafeMessage(error, "Delete failed.") });
    } finally {
      setDeletingKey(null);
    }
  }

  return (
    <section className="panel" aria-labelledby="r2-assets-title">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="section-heading">
          <div className="section-icon"><HardDrive size={21} /></div>
          <div>
            <h2 id="r2-assets-title">Custom Media &amp; SFX Library (Cloudflare R2)</h2>
            <p>
              {formatBytes(usage.usedBytes)} of {(usage.limitBytes / 1_000_000_000).toFixed(1)} GB hard cap ({usage.percent}%)
              {" · "}{usage.count} {usage.count === 1 ? "asset" : "assets"}
            </p>
          </div>
        </div>
        <button type="button" className="button button-secondary" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? "Hide library" : "Manage & upload"}
          <ChevronDown size={16} className={open ? "storage-chevron-open" : ""} />
        </button>
      </div>

      <div className="storage-track mt-3" role="progressbar" aria-label="Cloudflare R2 storage used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(usage.percent)}>
        <div className={usage.percent >= 85 ? "storage-fill storage-fill-warning" : "storage-fill"} style={{ width: `${Math.min(100, usage.percent)}%` }} />
      </div>

      {open && (
        <div className="mt-4 space-y-4">
          {data && data.configured === false && (
            <p className="queue-warning" role="status">
              Add <code>R2_ACCOUNT_ID</code>, <code>R2_ACCESS_KEY_ID</code>, and <code>R2_SECRET_ACCESS_KEY</code> to your environment to enable R2 uploads.
            </p>
          )}
          <Notice feedback={feedback} dismiss={() => setFeedback(null)} />

          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm">
              Asset type
              <select value={kind} onChange={(e) => setKind(e.target.value as CustomAssetKind)} disabled={uploading}>
                <option value="image">Image (PNG/JPG/WebP)</option>
                <option value="video">Short clip (MP4/MOV/WebM)</option>
                <option value="sfx">Sound effect (MP3/WAV/OGG)</option>
              </select>
            </label>
            <label className="text-sm flex-1 min-w-[200px]">
              Match tags (comma-separated, optional)
              <input
                type="text"
                value={tags}
                onChange={(e) => setTags(e.target.value)}
                placeholder={kind === "sfx" ? "whoosh, transition, pop" : "desk, study, lab"}
                disabled={uploading}
              />
            </label>
            <label className={`button button-primary cursor-pointer ${uploading || atHardCap || data?.configured === false ? "opacity-60 pointer-events-none" : ""}`}>
              {uploading ? <LoaderCircle className="spinner" size={16} /> : <Upload size={16} />}
              {atHardCap ? "9.0 GB cap reached" : uploading ? "Uploading…" : `Upload ${KIND_LABEL[kind].toLowerCase()}`}
              <input
                type="file"
                multiple
                accept={ACCEPT_BY_KIND[kind]}
                onChange={(e) => void handleFiles(e)}
                disabled={uploading || atHardCap || data?.configured === false}
                className="sr-only"
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="mode-switch" role="group" aria-label="Filter custom assets">
              <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>All ({data?.assets.length ?? 0})</button>
              <button type="button" aria-pressed={filter === "image"} onClick={() => setFilter("image")}><ImageIcon size={14} /> Images</button>
              <button type="button" aria-pressed={filter === "video"} onClick={() => setFilter("video")}><Film size={14} /> Clips</button>
              <button type="button" aria-pressed={filter === "sfx"} onClick={() => setFilter("sfx")}><Volume2 size={14} /> SFX</button>
            </div>
            <button type="button" className="text-button" disabled={loading} onClick={() => void refresh()}>
              {loading ? "Refreshing…" : "Refresh R2 usage"}
            </button>
          </div>

          {assets.length === 0 ? (
            <p className="text-sm text-[var(--muted)]">No custom {filter === "all" ? "assets" : KIND_LABEL[filter].toLowerCase()} in R2 yet.</p>
          ) : (
            <ul className="space-y-2 max-h-64 overflow-y-auto pr-1">
              {assets.map((asset) => (
                <li key={asset.key} className="flex items-center justify-between gap-3 rounded-lg border border-white/10 px-3 py-2 text-sm">
                  <div className="min-w-0">
                    <div className="font-medium truncate">{asset.name}</div>
                    <div className="text-xs text-[var(--muted)]">
                      {KIND_LABEL[asset.kind]} · {formatBytes(asset.size)}
                      {asset.tags.length > 0 ? ` · tags: ${asset.tags.slice(0, 5).join(", ")}` : ""}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="icon-button danger"
                    aria-label={`Delete ${asset.name}`}
                    disabled={deletingKey === asset.key}
                    onClick={() => void removeAsset(asset.key)}
                  >
                    {deletingKey === asset.key ? <LoaderCircle className="spinner" size={15} /> : <Trash2 size={15} />}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
