"use client";

import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useId, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Image as ImageIcon,
  LoaderCircle,
  Microscope,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import {
  PODCAST_ASSET_CATEGORIES,
  PODCAST_ASSET_CATEGORY_LABELS,
  PODCAST_COPYRIGHT_LABELS,
  PODCAST_COPYRIGHT_STATUSES,
  filterPodcastAssetsForVault,
  normalizeTagList,
  type PodcastAssetAutoLabelDraft,
  type PodcastAssetCategory,
  type PodcastCopyrightStatus,
  type PodcastVisualAsset,
} from "@/src/lib/podcast-assets";
import { Modal } from "./studio-shell";

type ListResponse = {
  ok: true;
  assets: PodcastVisualAsset[];
  counts: { total: number; verified: number; unverified: number };
};

type SingleAssetResponse = {
  ok: true;
  asset: PodcastVisualAsset;
  message?: string;
};

type AutoLabelResponse = {
  ok: true;
  draft: PodcastAssetAutoLabelDraft;
  model?: string;
};

type EditorFormState = {
  id: string;
  preview_url: string | null;
  filename: string;
  width: number | null;
  height: number | null;
  title: string;
  category: PodcastAssetCategory;
  organ_system: string;
  stain_or_modality: string;
  primary_concepts: string[];
  synonyms: string[];
  visible_structures: string[];
  negative_tags: string[];
  caption_label: string;
  exam_notes: string;
  copyright_status: PodcastCopyrightStatus;
  verified: boolean;
};

const ORGAN_SUGGESTIONS = [
  "Respiratory",
  "Cardiovascular",
  "Renal",
  "Neuroanatomy",
  "Gastrointestinal",
  "Musculoskeletal",
  "Endocrine",
  "Hematology",
  "Histology",
  "Immune & Lymphatic",
  "Reproductive",
  "Integumentary",
];

function formStateFromAsset(asset: PodcastVisualAsset): EditorFormState {
  return {
    id: asset.id,
    preview_url: asset.preview_url || null,
    filename: asset.filename,
    width: asset.width,
    height: asset.height,
    title: asset.title,
    category: asset.category,
    organ_system: asset.organ_system,
    stain_or_modality: asset.stain_or_modality,
    primary_concepts: [...asset.primary_concepts],
    synonyms: [...asset.synonyms],
    visible_structures: [...asset.visible_structures],
    negative_tags: [...asset.negative_tags],
    caption_label: asset.caption_label,
    exam_notes: asset.exam_notes,
    copyright_status: asset.copyright_status,
    verified: asset.verified,
  };
}

function TagChipEditor({
  label,
  hint,
  placeholder,
  values,
  onChange,
  variant = "default",
}: {
  label: string;
  hint: string;
  placeholder: string;
  values: string[];
  onChange: (next: string[]) => void;
  variant?: "default" | "danger";
}) {
  const [draft, setDraft] = useState("");
  const inputId = useId();

  function commit(raw: string) {
    const incoming = normalizeTagList(raw);
    if (!incoming.length) return;
    onChange(normalizeTagList([...values, ...incoming]));
    setDraft("");
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      commit(draft);
    } else if (event.key === "Backspace" && !draft && values.length) {
      onChange(values.slice(0, -1));
    }
  }

  return (
    <div className={"pv-chip-field" + (variant === "danger" ? " is-danger" : "")}>
      <label htmlFor={inputId} className="pv-chip-label">
        <span>
          {variant === "danger" && <ShieldAlert size={14} aria-hidden="true" />}
          {label}
        </span>
        <small>{hint}</small>
      </label>
      <div className="pv-chip-list" aria-label={label}>
        {values.map((tag) => (
          <span className={"pv-chip" + (variant === "danger" ? " is-danger" : "")} key={tag}>
            <span>{tag}</span>
            <button
              type="button"
              className="pv-chip-remove"
              aria-label={`Remove ${tag}`}
              onClick={() => onChange(values.filter((item) => item !== tag))}
            >
              <X size={13} aria-hidden="true" />
            </button>
          </span>
        ))}
        {!values.length && <span className="pv-chip-empty">No tags yet</span>}
      </div>
      <div className="pv-chip-input-row">
        <input
          id={inputId}
          type="text"
          value={draft}
          placeholder={placeholder}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
          onBlur={() => { if (draft.trim()) commit(draft); }}
        />
        <button
          type="button"
          className="button button-secondary pv-chip-add"
          disabled={!draft.trim()}
          onClick={() => commit(draft)}
        >
          <Plus size={15} aria-hidden="true" /> Add
        </button>
      </div>
    </div>
  );
}

export function PodcastAssetVault({
  request,
  onCountsChange,
}: {
  request: <T,>(path: string, init?: RequestInit) => Promise<T>;
  onCountsChange?: (counts: { total: number; verified: number; unverified: number }) => void;
}) {
  const [assets, setAssets] = useState<PodcastVisualAsset[]>([]);
  const [counts, setCounts] = useState({ total: 0, verified: 0, unverified: 0 });
  const [loading, setLoading] = useState(true);
  const [migrationMissing, setMigrationMissing] = useState(false);
  const [copiedBulkCmd, setCopiedBulkCmd] = useState(false);

  // Filters
  const [statusFilter, setStatusFilter] = useState<"all" | "verified" | "unverified">("all");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [searchQuery, setSearchQuery] = useState("");

  // Upload state
  const [files, setFiles] = useState<File[]>([]);
  const [batchHint, setBatchHint] = useState("");
  const [autoDraftOnUpload, setAutoDraftOnUpload] = useState(true);
  const [uploading, setUploading] = useState(false);

  // Card-level action & editor state
  const [labelingId, setLabelingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [editor, setEditor] = useState<EditorFormState | null>(null);
  const [editorHint, setEditorHint] = useState("");
  const [editorBusy, setEditorBusy] = useState<"save" | "label" | null>(null);
  const [editorNote, setEditorNote] = useState("");
  const [editorError, setEditorError] = useState("");

  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  const organDatalistId = useId();
  const fileInputId = useId();

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const result = await request<ListResponse>("/api/podcast-assets");
      const nextCounts = result.counts || { total: 0, verified: 0, unverified: 0 };
      setAssets(result.assets || []);
      setCounts(nextCounts);
      onCountsChange?.(nextCounts);
      setMigrationMissing(false);
      setError("");
    } catch (e) {
      const msg = e instanceof Error ? e.message : "Could not load Podcast Assets.";
      setMigrationMissing(/podcast_visual_assets|migration|schema/i.test(msg));
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [request, onCountsChange]);

  useEffect(() => {
    const timer = window.setTimeout(() => { void refresh(); }, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);

  const visibleAssets = useMemo(
    () =>
      filterPodcastAssetsForVault(assets, {
        query: searchQuery,
        category: categoryFilter,
        verified: statusFilter,
      }),
    [assets, searchQuery, categoryFilter, statusFilter],
  );

  async function handleUpload(event: FormEvent) {
    event.preventDefault();
    if (!files.length || uploading) return;
    setUploading(true);
    setError("");
    setMessage("");
    const warnings: string[] = [];
    let uploadedCount = 0;
    let labeledCount = 0;

    try {
      for (const [index, file] of files.entries()) {
        setMessage(`Uploading ${index + 1} of ${files.length}: ${file.name}`);
        const formData = new FormData();
        formData.set("file", file);
        formData.set("filename", file.name);
        if (batchHint.trim()) formData.set("organ_system", batchHint.trim().slice(0, 80));
        const created = await request<SingleAssetResponse>("/api/podcast-assets", {
          method: "POST",
          body: formData,
        });
        uploadedCount += 1;

        if (autoDraftOnUpload && created.asset?.id) {
          setMessage(`Auto-labeling ${index + 1} of ${files.length} with Gemini Vision…`);
          try {
            const labeled = await request<AutoLabelResponse>("/api/podcast-assets/auto-label", {
              method: "POST",
              body: JSON.stringify({
                id: created.asset.id,
                hint: batchHint.trim() || undefined,
              }),
            });
            await request<SingleAssetResponse>(`/api/podcast-assets/${encodeURIComponent(created.asset.id)}`, {
              method: "PATCH",
              body: JSON.stringify({
                ...labeled.draft,
                verified: false,
              }),
            });
            labeledCount += 1;
          } catch (labelErr) {
            warnings.push(
              `${file.name}: uploaded, but AI auto-label skipped (${labelErr instanceof Error ? labelErr.message : "try again in editor"}).`,
            );
          }
        }
      }

      setFiles([]);
      setBatchHint("");
      const summary = autoDraftOnUpload
        ? `Uploaded ${uploadedCount} image${uploadedCount === 1 ? "" : "s"} (${labeledCount} AI-drafted). Review tags and tap Verify & Save when ready.`
        : `Uploaded ${uploadedCount} image${uploadedCount === 1 ? "" : "s"} to Needs Review.`;
      setMessage(summary);
      if (warnings.length) setError(warnings[0]);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Upload failed.");
    } finally {
      setUploading(false);
    }
  }

  function openEditor(asset: PodcastVisualAsset) {
    setEditor(formStateFromAsset(asset));
    setEditorHint(asset.organ_system || "");
    setEditorNote("");
    setEditorError("");
  }

  async function autoLabelFromCard(asset: PodcastVisualAsset) {
    if (labelingId) return;
    setLabelingId(asset.id);
    setError("");
    setMessage("");
    try {
      const result = await request<AutoLabelResponse>("/api/podcast-assets/auto-label", {
        method: "POST",
        body: JSON.stringify({
          id: asset.id,
          hint: batchHint.trim() || asset.organ_system || undefined,
        }),
      });
      setEditor({
        ...formStateFromAsset(asset),
        ...result.draft,
        verified: false,
      });
      setEditorHint(batchHint.trim() || result.draft.organ_system || "");
      setEditorNote("AI draft generated (unverified). Review concepts & negative tags, then tap Verify & Save.");
      setEditorError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "AI auto-label failed.");
    } finally {
      setLabelingId(null);
    }
  }

  async function autoLabelInEditor() {
    if (!editor || editorBusy) return;
    setEditorBusy("label");
    setEditorError("");
    setEditorNote("");
    try {
      const result = await request<AutoLabelResponse>("/api/podcast-assets/auto-label", {
        method: "POST",
        body: JSON.stringify({
          id: editor.id,
          hint: editorHint.trim() || editor.organ_system || undefined,
        }),
      });
      setEditor((current) =>
        current
          ? {
              ...current,
              ...result.draft,
              // Never auto-verify from AI vision output
              verified: false,
            }
          : null,
      );
      setEditorNote("AI draft loaded (unverified). Review every tag & Negative Tag before verifying.");
    } catch (e) {
      setEditorError(e instanceof Error ? e.message : "AI Vision auto-label failed.");
    } finally {
      setEditorBusy(null);
    }
  }

  async function saveEditor(verifiedOverride?: boolean) {
    if (!editor || editorBusy) return;
    const title = editor.title.trim();
    if (!title) {
      setEditorError("Enter a clear canonical title before saving.");
      return;
    }
    setEditorBusy("save");
    setEditorError("");
    setEditorNote("");
    const nextVerified = typeof verifiedOverride === "boolean" ? verifiedOverride : editor.verified;
    try {
      const result = await request<SingleAssetResponse>(`/api/podcast-assets/${encodeURIComponent(editor.id)}`, {
        method: "PATCH",
        body: JSON.stringify({
          title,
          category: editor.category,
          organ_system: editor.organ_system.trim(),
          stain_or_modality: editor.stain_or_modality.trim(),
          primary_concepts: editor.primary_concepts,
          synonyms: editor.synonyms,
          visible_structures: editor.visible_structures,
          negative_tags: editor.negative_tags,
          caption_label: editor.caption_label.trim(),
          exam_notes: editor.exam_notes.trim(),
          copyright_status: editor.copyright_status,
          verified: nextVerified,
        }),
      });
      setEditor(null);
      setMessage(result.message || (nextVerified ? "Asset verified for strict cutaways." : "Draft saved."));
      await refresh();
    } catch (e) {
      setEditorError(e instanceof Error ? e.message : "Could not save Podcast Asset.");
    } finally {
      setEditorBusy(null);
    }
  }

  async function deleteAsset(asset: PodcastVisualAsset) {
    if (deletingId) return;
    if (typeof window !== "undefined" && !window.confirm(`Delete "${asset.title}" from the Podcast Asset Vault and R2?`)) {
      return;
    }
    setDeletingId(asset.id);
    setError("");
    setMessage("");
    try {
      const result = await request<{ ok: true; message?: string }>(`/api/podcast-assets/${encodeURIComponent(asset.id)}`, {
        method: "DELETE",
      });
      setMessage(result.message || "Podcast asset deleted.");
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not delete Podcast Asset.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <section className="panel pv-vault" aria-labelledby="pv-vault-title">
      <div className="section-heading">
        <div className="section-icon"><Microscope size={20} aria-hidden="true" /></div>
        <div>
          <h2 id="pv-vault-title">Podcast Asset Vault</h2>
          <p>
            Verified histology slides, anatomy models, and diagrams for strict Podcast cutaways
            {" · "}
            <strong>{counts.verified}</strong> verified / <strong>{counts.total}</strong> total
          </p>
          <small className="storage-caption">
            Only <strong>Verified</strong> assets match automatic cutaways. Add <strong>Negative Tags</strong> to block look-alike slides.
          </small>
        </div>
        <button
          className="icon-button"
          type="button"
          aria-label="Refresh Podcast Assets"
          onClick={() => void refresh()}
          disabled={loading}
        >
          <RefreshCw size={17} className={loading ? "spinner" : ""} aria-hidden="true" />
        </button>
      </div>

      {migrationMissing && (
        <div className="r2-setup" role="alert">
          <strong>Supabase migration required</strong>
          <p>
            Run <code>supabase/migrations/20261229160000_podcast_visual_assets.sql</code> in the Supabase SQL Editor to create the <code>podcast_visual_assets</code> table, GIN indexes, and RLS policies.
          </p>
        </div>
      )}

      <form className="pv-upload-form" onSubmit={(event) => void handleUpload(event)}>
        <div className="upload-card">
          <span className="upload-card-label">Upload lecture models, diagrams, or histology slides</span>
          <label className="upload-picker" htmlFor={fileInputId}>
            <UploadCloud size={18} aria-hidden="true" />
            <span>
              {files.length
                ? files.length === 1
                  ? files[0].name
                  : `${files.length} images selected`
                : "Choose PNG, JPG, or WebP from phone or files"}
            </span>
            <small>
              {files.length
                ? `${(files.reduce((sum, f) => sum + f.size, 0) / 1_000_000).toFixed(1)} MB total · stored privately in R2 podcast-assets/`
                : "Single or multi-file upload (up to 12 MiB each)"}
            </small>
          </label>
          <input
            id={fileInputId}
            className="visually-hidden"
            type="file"
            multiple
            accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp"
            onChange={(event) => setFiles(Array.from(event.target.files || []))}
          />
        </div>

        <div className="pv-upload-options">
          <label className="pv-hint-input">
            Batch hint <small>Optional topic or course</small>
            <input
              type="text"
              maxLength={140}
              value={batchHint}
              placeholder="e.g. Cardiovascular Histology, Respiratory Models"
              onChange={(event) => setBatchHint(event.target.value)}
            />
          </label>
          <label className="checkbox checkbox-detailed pv-autodraft-toggle">
            <input
              type="checkbox"
              checked={autoDraftOnUpload}
              onChange={(event) => setAutoDraftOnUpload(event.target.checked)}
            />
            <span>
              Auto-draft labels with AI on upload
              <small>Generates draft concepts &amp; negative tags via Gemini Vision — stays &ldquo;Needs Review&rdquo; until you verify.</small>
            </span>
          </label>
          {files.length > 0 && (
            <div className="pv-upload-actions">
              <button className="button button-primary" type="submit" disabled={uploading}>
                {uploading ? <LoaderCircle className="spinner" size={16} aria-hidden="true" /> : <UploadCloud size={16} aria-hidden="true" />}
                {uploading ? "Uploading…" : files.length > 1 ? `Upload ${files.length} images` : "Upload image"}
              </button>
              <button
                type="button"
                className="button button-quiet"
                disabled={uploading}
                onClick={() => setFiles([])}
              >
                Clear
              </button>
            </div>
          )}
        </div>
      </form>

      <details className="pv-bulk-guide">
        <summary>Bulk Import (.zip or folder with <code>manifest.json</code> + <code>images/</code>)</summary>
        <p>
          Ingest curated lecture packs deterministically (zero LLM calls, SHA-256 deduplicated, R2-only image storage, lands in <strong>Needs Review</strong>):
        </p>
        <div className="pv-bulk-cmd-row">
          <code>node scripts/import-podcast-assets.mjs ./lecture-batch.zip --owner-email your@email.com</code>
          <button
            type="button"
            className="button button-secondary"
            onClick={() => {
              void navigator.clipboard?.writeText("node scripts/import-podcast-assets.mjs ./lecture-batch.zip --owner-email your@email.com");
              setCopiedBulkCmd(true);
              window.setTimeout(() => setCopiedBulkCmd(false), 2000);
            }}
          >
            {copiedBulkCmd ? "Copied" : "Copy CLI"}
          </button>
        </div>
        <small>Add <code>--dry-run</code> first to validate schema, dimensions, and duplicate hashes without uploading.</small>
      </details>

      {message && <p className="r2-success" role="status">{message}</p>}
      {error && <p className="queue-warning" role="alert">{error}</p>}

      <div className="pv-filter-bar">
        <div className="filters pv-status-filters" role="group" aria-label="Verification status filter">
          <button type="button" aria-pressed={statusFilter === "all"} onClick={() => setStatusFilter("all")}>
            All <span>{counts.total}</span>
          </button>
          <button type="button" aria-pressed={statusFilter === "verified"} onClick={() => setStatusFilter("verified")}>
            Verified <span>{counts.verified}</span>
          </button>
          <button type="button" aria-pressed={statusFilter === "unverified"} onClick={() => setStatusFilter("unverified")}>
            Needs Review <span>{counts.unverified}</span>
          </button>
        </div>

        <div className="pv-filter-inputs">
          <label className="pv-category-select" aria-label="Filter by category">
            <select value={categoryFilter} onChange={(event) => setCategoryFilter(event.target.value)}>
              <option value="all">All Categories</option>
              {PODCAST_ASSET_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>{PODCAST_ASSET_CATEGORY_LABELS[cat]}</option>
              ))}
            </select>
          </label>
          <label className="queue-search pv-search" aria-label="Search Podcast Assets">
            <Search size={15} aria-hidden="true" />
            <input
              type="search"
              value={searchQuery}
              placeholder="Search title, concepts, structures, negative tags…"
              onChange={(event) => setSearchQuery(event.target.value)}
            />
          </label>
        </div>
      </div>

      <div className="pv-grid-container">
        {loading && !assets.length ? (
          <p className="queue-empty">
            <LoaderCircle className="spinner" size={20} aria-hidden="true" /> Loading Podcast Asset Vault…
          </p>
        ) : !visibleAssets.length ? (
          <div className="queue-empty">
            <Microscope size={24} aria-hidden="true" />
            <h3>{assets.length ? "No assets match your filters" : "Your Podcast Asset Vault is empty"}</h3>
            <p>
              {assets.length
                ? "Try clearing the search query or switching to All."
                : "Upload histology slides, anatomy models, or diagrams above, run AI Auto-Label, and verify them for strict podcast cutaways."}
            </p>
          </div>
        ) : (
          <div className="pv-grid">
            {visibleAssets.map((asset) => {
              const isLabeling = labelingId === asset.id;
              const isDeleting = deletingId === asset.id;
              return (
                <article className="pv-card" key={asset.id}>
                  <button
                    type="button"
                    className="pv-card-thumb"
                    onClick={() => openEditor(asset)}
                    aria-label={`Edit ${asset.title}`}
                  >
                    {asset.preview_url ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img src={asset.preview_url} alt={asset.title} loading="lazy" />
                    ) : (
                      <span className="pv-card-thumb-fallback" aria-hidden="true">
                        <ImageIcon size={24} />
                      </span>
                    )}
                    <span className={"pv-status-badge " + (asset.verified ? "is-verified" : "is-review")}>
                      {asset.verified ? (
                        <>
                          <CheckCircle2 size={12} aria-hidden="true" /> Verified
                        </>
                      ) : (
                        <>
                          <AlertTriangle size={12} aria-hidden="true" /> Needs Review
                        </>
                      )}
                    </span>
                  </button>

                  <div className="pv-card-body">
                    <div className="pv-card-meta">
                      <span className="pv-meta-pill">{PODCAST_ASSET_CATEGORY_LABELS[asset.category]}</span>
                      {asset.organ_system && <span className="pv-meta-pill">{asset.organ_system}</span>}
                      {asset.stain_or_modality && <span className="pv-meta-pill">{asset.stain_or_modality}</span>}
                    </div>
                    <h3 className="pv-card-title">{asset.title}</h3>
                    {asset.caption_label && asset.caption_label !== asset.title && (
                      <p className="pv-card-caption">Label: {asset.caption_label}</p>
                    )}

                    {!!asset.primary_concepts.length && (
                      <div className="asset-tags" aria-label="Primary concepts">
                        {asset.primary_concepts.slice(0, 4).map((concept) => (
                          <span className="asset-tag-pill" key={concept}>{concept}</span>
                        ))}
                        {asset.primary_concepts.length > 4 && (
                          <span className="asset-tag-pill">+{asset.primary_concepts.length - 4}</span>
                        )}
                      </div>
                    )}

                    <div className="pv-card-signals">
                      <span className={asset.negative_tags.length ? "pv-neg-signal" : "pv-neg-signal is-empty"}>
                        <ShieldAlert size={13} aria-hidden="true" />
                        {asset.negative_tags.length
                          ? `Never match (${asset.negative_tags.length}): ${asset.negative_tags.slice(0, 2).join(", ")}${asset.negative_tags.length > 2 ? "…" : ""}`
                          : "No negative tags yet"}
                      </span>
                    </div>

                    <div className="pv-card-actions">
                      <button
                        type="button"
                        className="button button-secondary"
                        disabled={isLabeling || isDeleting}
                        onClick={() => void autoLabelFromCard(asset)}
                      >
                        {isLabeling ? <LoaderCircle className="spinner" size={14} aria-hidden="true" /> : <Sparkles size={14} aria-hidden="true" />}
                        {isLabeling ? "Labeling…" : "Auto-Label with AI"}
                      </button>
                      <button
                        type="button"
                        className="button button-primary"
                        disabled={isLabeling || isDeleting}
                        onClick={() => openEditor(asset)}
                      >
                        <Pencil size={14} aria-hidden="true" /> {asset.verified ? "Edit" : "Review & Verify"}
                      </button>
                      <button
                        type="button"
                        className="icon-button danger"
                        aria-label={`Delete ${asset.title}`}
                        disabled={isLabeling || isDeleting}
                        onClick={() => void deleteAsset(asset)}
                      >
                        {isDeleting ? <LoaderCircle className="spinner" size={15} aria-hidden="true" /> : <Trash2 size={15} aria-hidden="true" />}
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>

      {editor && (
        <Modal
          titleId="pv-editor-title"
          close={() => { if (!editorBusy) setEditor(null); }}
          className="editor-dialog pv-editor-dialog"
        >
          <div className="dialog-header">
            <div>
              <p>Semantic Podcast Asset Editor</p>
              <h1 id="pv-editor-title" className="pv-dialog-heading">
                {editor.verified ? "Verified Asset" : "Review & Verify Asset"}
              </h1>
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label="Close asset editor"
              disabled={editorBusy !== null}
              onClick={() => setEditor(null)}
            >
              <X size={18} aria-hidden="true" />
            </button>
          </div>

          <div className="editor-body pv-editor-body">
            <div className="pv-editor-hero">
              <div className="pv-editor-preview">
                {editor.preview_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={editor.preview_url} alt={editor.title || editor.filename} />
                ) : (
                  <ImageIcon size={32} aria-hidden="true" />
                )}
              </div>
              <div className="pv-editor-ai-bar">
                <small className="asset-filename">
                  {editor.filename}
                  {editor.width && editor.height ? ` · ${editor.width}×${editor.height}px` : ""}
                </small>
                <div className="pv-editor-ai-controls">
                  <input
                    type="text"
                    value={editorHint}
                    maxLength={140}
                    placeholder="Optional AI hint (e.g. Trachea H&E slide)"
                    aria-label="Optional AI auto-label hint"
                    onChange={(event) => setEditorHint(event.target.value)}
                  />
                  <button
                    type="button"
                    className="button button-secondary"
                    disabled={editorBusy !== null}
                    onClick={() => void autoLabelInEditor()}
                  >
                    {editorBusy === "label" ? <LoaderCircle className="spinner" size={15} aria-hidden="true" /> : <Sparkles size={15} aria-hidden="true" />}
                    {editorBusy === "label" ? "Inspecting…" : "Auto-Label with AI"}
                  </button>
                </div>
              </div>
            </div>

            {editorNote && <p className="r2-success pv-inline-msg" role="status">{editorNote}</p>}
            {editorError && <p className="queue-warning pv-inline-msg" role="alert">{editorError}</p>}

            <div className="editor-details pv-editor-fields">
              <label className="editor-wide">
                Canonical Title
                <input
                  type="text"
                  maxLength={180}
                  required
                  autoFocus
                  value={editor.title}
                  placeholder="e.g. Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)"
                  onChange={(event) => setEditor({ ...editor, title: event.target.value })}
                />
              </label>

              <label>
                Category
                <select
                  value={editor.category}
                  onChange={(event) => setEditor({ ...editor, category: event.target.value as PodcastAssetCategory })}
                >
                  {PODCAST_ASSET_CATEGORIES.map((cat) => (
                    <option key={cat} value={cat}>{PODCAST_ASSET_CATEGORY_LABELS[cat]}</option>
                  ))}
                </select>
              </label>

              <label>
                Organ System
                <input
                  type="text"
                  list={organDatalistId}
                  maxLength={80}
                  value={editor.organ_system}
                  placeholder="e.g. Respiratory, Cardiovascular"
                  onChange={(event) => setEditor({ ...editor, organ_system: event.target.value })}
                />
                <datalist id={organDatalistId}>
                  {ORGAN_SUGGESTIONS.map((item) => <option key={item} value={item} />)}
                </datalist>
              </label>

              <label>
                Stain / Modality
                <input
                  type="text"
                  maxLength={80}
                  value={editor.stain_or_modality}
                  placeholder="e.g. H&E, PAS, 3D Plastic Model, Schematic"
                  onChange={(event) => setEditor({ ...editor, stain_or_modality: event.target.value })}
                />
              </label>

              <label>
                Copyright Status
                <select
                  value={editor.copyright_status}
                  onChange={(event) => setEditor({ ...editor, copyright_status: event.target.value as PodcastCopyrightStatus })}
                >
                  {PODCAST_COPYRIGHT_STATUSES.map((status) => (
                    <option key={status} value={status}>{PODCAST_COPYRIGHT_LABELS[status]}</option>
                  ))}
                </select>
              </label>

              <label className="editor-wide">
                On-Screen Label <small>Short clean overlay text shown during podcast cutaways</small>
                <input
                  type="text"
                  maxLength={140}
                  value={editor.caption_label}
                  placeholder="e.g. Trachea — Pseudostratified Ciliated Epithelium (H&E)"
                  onChange={(event) => setEditor({ ...editor, caption_label: event.target.value })}
                />
              </label>
            </div>

            <div className="pv-chips-stack">
              <TagChipEditor
                label="Primary Concepts"
                hint="Exact high-yield medical terms this image proves"
                placeholder="e.g. pseudostratified ciliated columnar epithelium"
                values={editor.primary_concepts}
                onChange={(primary_concepts) => setEditor({ ...editor, primary_concepts })}
              />
              <TagChipEditor
                label="Synonyms & Abbreviations"
                hint="Alternate names, abbreviations, eponyms"
                placeholder="e.g. respiratory epithelium, pcce"
                values={editor.synonyms}
                onChange={(synonyms) => setEditor({ ...editor, synonyms })}
              />
              <TagChipEditor
                label="Visible Structures"
                hint="Specific labeled or clearly visible features inside the image"
                placeholder="e.g. cilia, goblet cells, basement membrane"
                values={editor.visible_structures}
                onChange={(visible_structures) => setEditor({ ...editor, visible_structures })}
              />
              <TagChipEditor
                label="Never Match (Negative Tags)"
                hint="Look-alike concepts this image MUST NEVER match in strict podcast cutaways"
                placeholder="e.g. stratified squamous epithelium, simple columnar"
                values={editor.negative_tags}
                onChange={(negative_tags) => setEditor({ ...editor, negative_tags })}
                variant="danger"
              />
            </div>

            <label className="pv-notes-field">
              Exam Notes <small>High-yield explanation &amp; teaching pearls for scripts &amp; MCP catalog</small>
              <textarea
                rows={3}
                maxLength={1600}
                value={editor.exam_notes}
                placeholder="Distinguishing visual cues, key exam points, common traps…"
                onChange={(event) => setEditor({ ...editor, exam_notes: event.target.value })}
              />
            </label>

            <label className={"checkbox checkbox-detailed pv-verify-box" + (editor.verified ? " is-checked" : "")}>
              <input
                type="checkbox"
                checked={editor.verified}
                onChange={(event) => setEditor({ ...editor, verified: event.target.checked })}
              />
              <span>
                <strong>Verified for Strict Cutaways</strong>
                <small>
                  Confirm the title, concepts, and Negative Tags are medically accurate. Only verified assets are eligible for automatic Podcast cutaways.
                </small>
              </span>
            </label>
          </div>

          <div className="dialog-footer pv-editor-footer">
            <button
              type="button"
              className="button button-quiet"
              disabled={editorBusy !== null}
              onClick={() => setEditor(null)}
            >
              Cancel
            </button>
            <div className="pv-editor-save-group">
              <button
                type="button"
                className="button button-secondary"
                disabled={editorBusy !== null}
                onClick={() => void saveEditor(editor.verified)}
              >
                {editorBusy === "save" ? <LoaderCircle className="spinner" size={15} aria-hidden="true" /> : <Check size={15} aria-hidden="true" />}
                Save Draft
              </button>
              <button
                type="button"
                className="button button-primary"
                disabled={editorBusy !== null}
                onClick={() => void saveEditor(true)}
              >
                {editorBusy === "save" ? <LoaderCircle className="spinner" size={15} aria-hidden="true" /> : <CheckCircle2 size={15} aria-hidden="true" />}
                Verify &amp; Save
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
