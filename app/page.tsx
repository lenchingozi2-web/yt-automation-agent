"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { User } from "@supabase/supabase-js";
import Link from "next/link";
import { BarChart3, Clapperboard, Film, FolderOpen, LoaderCircle, Moon, Newspaper, Plus, Sun } from "lucide-react";
import { getSupabaseClient } from "@/src/lib/supabase";
import { DEFAULT_FEMALE_CO_HOST_AVATAR_KEY, DEFAULT_USER_HOST_AVATAR_KEY, normalizeDraft, normalizeVideo, toSafeMessage, type CustomFillMode, type Draft, type StudioVideo, type ThumbnailMode } from "@/src/lib/studio";
import type { DownloadVariant } from "@/src/lib/studio-download";
import { MAX_VIDEO_SECONDS, MAX_VIDEO_MINUTES } from "@/src/lib/studio-limits";
import type { R2Asset } from "@/src/lib/studio-r2";
import { normalizeCustomFillMode, unassignedStrictManualScenes } from "@/src/lib/studio-custom-match";
import { Brand, Notice, PolicyLinks, SignIn, type Feedback } from "./components/studio-shell";
import { Composer, type ComposerPodcastSettings } from "./components/composer";
import { ProductionQueue, type RevisionInput } from "./components/production-queue";
import { SceneEditor } from "./components/scene-editor";
import { StudioOverview, type AiBudget, type StorageInfo } from "./components/studio-overview";
import { R2AssetManager } from "./components/r2-asset-manager";
import { PodcastAssetVault } from "./components/podcast-asset-vault";

type Quota = { used: number; limit: number };
type QueueData = { videos: StudioVideo[]; quota: Quota; version?: string | null };
type QueueResponse = QueueData | { unchanged: true; version: string };
type InstallEvent = Event & { prompt: () => Promise<unknown> };
type MobileSection = "overview" | "create" | "assets" | "queue" | "briefing";
type AssetsTab = "podcast" | "r2";

function useWorkspace(user: User, request: <T>(path: string, init?: RequestInit) => Promise<T>) {
  const [data, setData] = useState<QueueData | null>(null);
  const [storage, setStorage] = useState<StorageInfo | null>(null);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [storageLoading, setStorageLoading] = useState(false);
  const [aiBudget, setAiBudget] = useState<AiBudget | null>(null);
  const [aiBudgetError, setAiBudgetError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const queueVersion = useRef<string | null>(null);
  const pendingStorage = useRef<AbortController | null>(null);
  const updateVideo = useCallback((video: StudioVideo) => {
    pending.current?.abort();
    queueVersion.current = null;
    setData((current) => current && { ...current, videos: current.videos.map((item) => item.id === video.id ? normalizeVideo(video) : item) });
  }, []);
  const active = data?.videos.some((video) => video.status === "pending" || video.status === "rendering" ||
    video.publish_status === "pending" || video.publish_status === "uploading" ||
    ["pending", "retry"].includes(video.thumbnail_publish_status ?? "") || ["completed", "skipped"].includes(video.promotion_status ?? ""));

  const refresh = useCallback(async (manual = false) => {
    if (pending.current && !manual) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    if (manual) setRefreshing(true);
    try {
      const version = !manual && queueVersion.current;
      const result = await request<QueueResponse>("/api/videos" + (version ? "?version=" + encodeURIComponent(version) : ""), { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (!("unchanged" in result)) {
        queueVersion.current = result.version ?? null;
        setData({ ...result, videos: result.videos.map(normalizeVideo) });
      }
      setError("");
    } catch (failure) {
      if (!controller.signal.aborted) setError(toSafeMessage(failure, "The queue could not be refreshed."));
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        setRefreshing(false);
      }
    }
  }, [request]);

  const refreshStorage = useCallback(async () => {
    if (pendingStorage.current) return;
    const controller = new AbortController();
    pendingStorage.current = controller;
    setStorageLoading(true);
    try {
      const [storageResult, budgetResult] = await Promise.allSettled([
        request<StorageInfo>("/api/storage", { signal: controller.signal }),
        request<AiBudget>("/api/ai-budget", { signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;
      if (storageResult.status === "fulfilled") setStorage(storageResult.value);
      else setStorage(null);
      if (budgetResult.status === "fulfilled") {
        setAiBudget(budgetResult.value);
        setAiBudgetError("");
      } else {
        setAiBudget(null);
        setAiBudgetError(toSafeMessage(budgetResult.reason, "Modal AI credit is unavailable."));
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setStorage(null);
        setAiBudget(null);
        setAiBudgetError(toSafeMessage(failure, "Resource usage could not be refreshed."));
      }
    } finally {
      if (pendingStorage.current === controller) {
        pendingStorage.current = null;
        setStorageLoading(false);
      }
    }
  }, [request]);

  useEffect(() => {
    queueVersion.current = null;
    const initial = window.setTimeout(() => { void refresh(); void refreshStorage(); }, 0);
    return () => {
      window.clearTimeout(initial);
      pending.current?.abort();
      pendingStorage.current?.abort();
      pending.current = null;
      pendingStorage.current = null;
    };
  }, [user.id, refresh, refreshStorage]);

  useEffect(() => {
    function refreshVisible() {
      if (document.visibilityState === "visible") void refresh();
    }
    // The full queue includes scripts and scene metadata. Avoid repeatedly transferring
    // unchanged rows while idle; returning to the tab and manual actions still refresh immediately.
    const interval = error ? 120_000 : active ? 20_000 : 300_000;
    const timer = window.setInterval(refreshVisible, interval);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [active, error, refresh]);

  return { data, storage, aiBudget, aiBudgetError, error, refreshing, storageLoading, refresh, refreshStorage, updateVideo };
}

function Workspace({ user, install, signOut }: { user: User; install: (() => void) | null; signOut: () => Promise<void> }) {
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [topic, setTopic] = useState("");
  const [editorFeedback, setEditorFeedback] = useState<Feedback | null>(null);
  const [workflowMode, setWorkflowMode] = useState<"auto" | "cinema" | "custom" | "podcast">("auto");
  const [mobileSection, setMobileSection] = useState<MobileSection>("overview");
  const [assetsTab, setAssetsTab] = useState<AssetsTab>("podcast");
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [r2Assets, setR2Assets] = useState<R2Asset[]>([]);
  const rememberAssets = useCallback((assets: R2Asset[]) => setR2Assets(assets), []);
  const [verifiedPodcastAssetsCount, setVerifiedPodcastAssetsCount] = useState<number | null>(null);
  const rememberPodcastAssetCounts = useCallback((counts: { total: number; verified: number; unverified: number }) => {
    setVerifiedPodcastAssetsCount(counts.verified);
  }, []);
  const actionLock = useRef(false);
  const draftId = useRef<string | null>(null);
  const request = useCallback(async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
    const { data } = await getSupabaseClient()!.auth.getSession();
    if (!data.session?.access_token) throw new Error("Your session ended. Sign in again.");
    const response = await fetch(path, {
      ...init, cache: "no-store",
      headers: { Authorization: "Bearer " + data.session.access_token, ...(init.body && !(init.body instanceof FormData) ? { "Content-Type": "application/json" } : {}) },
    });
    const rawText = await response.text().catch(() => "");
    let result: { ok?: unknown; stage?: unknown; error?: unknown; detail?: unknown } | null = null;
    if (rawText.trim()) {
      try { result = JSON.parse(rawText) as { ok?: unknown; stage?: unknown; error?: unknown; detail?: unknown }; } catch { result = null; }
    }
    if (!response.ok || (result && "ok" in result && result.ok === false)) {
      const stage = typeof result?.stage === "string" && result.stage.trim() ? `[${result.stage.trim()}] ` : "";
      const safeBody = rawText.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim().slice(0, 220);
      const detail = toSafeMessage(result?.error ?? result?.detail, safeBody || response.statusText || "Studio could not complete the request. Try again.");
      throw new Error(result ? `${stage}${detail}` : `HTTP ${response.status}: ${detail}`);
    }
    return result as T;
  }, []);
  const { data, storage, aiBudget, aiBudgetError, error, refreshing, storageLoading, refresh, refreshStorage, updateVideo } = useWorkspace(user, request);
  const modeLabel = workflowMode === "auto" ? "Auto Video" : workflowMode === "cinema" ? "AI Cinema" : workflowMode === "custom" ? "Custom Video" : "Podcast Studio";
  const sectionCopy: Record<MobileSection, { title: string; description: string }> = {
    overview: { title: "Overview", description: "Your production status and studio resources." },
    create: { title: "Create video", description: "Prepare a new video for review and rendering." },
    queue: { title: "Production queue", description: "Review renders, manage drafts, and approve uploads." },
    assets: { title: "Asset library", description: "Manage the media used in your productions." },
    briefing: { title: "Daily briefing", description: "Review researched stories before creating a production." },
  };

  useEffect(() => {
    const saved = window.localStorage.getItem("lenxiq-studio-theme");
    // Restore the user's persisted appearance preference after hydration.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (saved === "light" || saved === "dark") setTheme(saved);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    window.localStorage.setItem("lenxiq-studio-theme", theme);
  }, [theme]);


  function edit(next: Draft) {
    draftId.current = crypto.randomUUID();
    setDraft(next);
    setEditorFeedback(null);
  }

  function importFull(next: Draft, notes: string[] = []) {
    edit(next);
    if (notes.length) setEditorFeedback({ kind: "success", message: "One complete video imported.", detail: notes.join(" ") });
  }

  function podcastDescription(title: string) {
    const subject = title.trim() || "this episode";
    return `In this LenxiQ Podcast episode, we explore ${subject}. Join LenxiQ and the co-presenter for an audio-driven discussion with clear explanations, practical context, and key takeaways for viewers.`;
  }

  function createPodcastFromAsset(asset: { file_key: string; display_name: string }) {
    const title = asset.display_name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim() || "Podcast Studio episode";
    setMobileSection("create");
    edit({ title, description: podcastDescription(title), tags: ["podcast"], format: "16:9", duration_seconds: 60,
      thumbnail_mode: "brand",
      custom_creation: true, podcast_mode: true, podcast_source_key: asset.file_key,
      podcast_host_a_asset_key: DEFAULT_USER_HOST_AVATAR_KEY, podcast_host_b_asset_key: DEFAULT_FEMALE_CO_HOST_AVATAR_KEY,
      avatar_mode: "off", scenes: [{ scene_number: 1, narration: "Uploaded podcast audio", search_queries: [] }] });
    setEditorFeedback({ kind: "success", message: "Podcast ready to render.", detail: "Your uploaded audio is selected. Confirm the two hosts, then choose Save / Render Podcast." });
  }

  async function action(key: string, perform: () => Promise<void>, inEditor = false) {
    if (actionLock.current) return false;
    actionLock.current = true;
    setBusy(key);
    (inEditor ? setEditorFeedback : setFeedback)(null);
    try {
      await perform();
      return true;
    } catch (failure) {
      (inEditor ? setEditorFeedback : setFeedback)({ kind: "error", message: toSafeMessage(failure, "The action could not be completed.") });
      return false;
    } finally {
      actionLock.current = false;
      setBusy(null);
    }
  }

  function post<T>(path: string, payload: object) {
    return request<T>(path, { method: "POST", body: JSON.stringify(payload) });
  }

  type GenerateResult = { draft: Draft; video?: StudioVideo; message: string; note?: string };
  type RenderResult = { message: string; note?: string; video?: StudioVideo };
  type DownloadUrlResult = { ok: true; download_url: string; filename: string; variant: DownloadVariant; source: "r2" | "supabase" };

  function triggerNativeDownload(downloadUrl: string, filename: string) {
    const anchor = document.createElement("a");
    anchor.href = downloadUrl;
    anchor.download = filename;
    anchor.rel = "noopener";
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    window.setTimeout(() => anchor.remove(), 1000);
  }

  async function downloadVideo(video: StudioVideo, variant: DownloadVariant = "review") {
    const token = `${video.id}:${variant}`;
    if (downloadingId) return;
    setDownloadingId(token);
    setFeedback(null);
    try {
      const result = await request<DownloadUrlResult>(
        `/api/videos/download?id=${encodeURIComponent(video.id)}&variant=${encodeURIComponent(variant)}&mode=url`,
      );
      triggerNativeDownload(result.download_url, result.filename);
      setFeedback({
        kind: "success",
        message: variant === "master" ? "Master download started." : "Video download started.",
        detail: `Saving ${result.filename} to your device.`,
      });
    } catch (failure) {
      setFeedback({
        kind: "error",
        message: toSafeMessage(failure, "This video file could not be downloaded. It may be missing or expired from storage."),
      });
    } finally {
      setDownloadingId(null);
    }
  }

  async function downloadRenderAsset(asset: R2Asset) {
    const key = asset.key || asset.file_key;
    if (downloadingId || !key) return;
    setDownloadingId(`asset:${key}`);
    setFeedback(null);
    try {
      const title = asset.label || asset.display_name || asset.filename;
      const result = await request<DownloadUrlResult>(
        `/api/videos/download?key=${encodeURIComponent(key)}&title=${encodeURIComponent(title)}&mode=url`,
      );
      triggerNativeDownload(result.download_url, result.filename);
      setFeedback({
        kind: "success",
        message: "Render download started.",
        detail: `Saving ${result.filename} to your device.`,
      });
    } catch (failure) {
      setFeedback({
        kind: "error",
        message: toSafeMessage(failure, "That render file is missing or expired from R2 storage."),
      });
    } finally {
      setDownloadingId(null);
    }
  }

  async function generate(prompt: string, duration: number, format: Draft["format"], review: boolean, requestId: string, customCreation: boolean, podcastMode: boolean, template?: Draft["template"], clipAudioMode?: Draft["clip_audio_mode"], footageFillMode?: Draft["footage_fill_mode"], aiSettings?: { ai_cinema_mode: boolean; ai_video_tier: Draft["ai_video_tier"]; ai_strategy: Draft["ai_strategy"]; ai_style_bible: string; ai_fallback_on_cap: boolean; ai_include_presenter: boolean; ai_lipsync_enabled: boolean }, customFillMode?: CustomFillMode, thumbnailMode: ThumbnailMode = "brand", podcastSettings?: ComposerPodcastSettings) {
    return action("generate", async () => {
      setTopic(prompt);
      const customFields = customCreation
        ? { template, clip_audio_mode: clipAudioMode, footage_fill_mode: footageFillMode, custom_fill_mode: customFillMode }
        : {};
      const podcastFields = podcastMode && podcastSettings
        ? {
            host_a_voice: podcastSettings.host_a_voice,
            host_b_voice: podcastSettings.host_b_voice,
            podcast_cutaway_mode: podcastSettings.podcast_cutaway_mode,
            podcast_display_mode: podcastSettings.podcast_display_mode,
            podcast_script_mode: podcastSettings.podcast_script_mode,
            lipsync_enabled: podcastSettings.lipsync_enabled,
            show_captions: true,
          }
        : {};
      const result = await post<GenerateResult>("/api/generate", { prompt, duration, format, autoRender: !review, requestId, custom_creation: customCreation, podcast_mode: podcastMode, ...customFields, ...podcastFields, thumbnail_mode: thumbnailMode, skip_source_verification: customCreation || Boolean(aiSettings?.ai_cinema_mode) || podcastMode, ...aiSettings });
      if (review || !result.video) {
        edit({
          ...aiSettings,
          ...normalizeDraft(result.draft),
          ...podcastFields,
          thumbnail_mode: thumbnailMode,
          custom_creation: customCreation || podcastMode,
          podcast_mode: podcastMode,
          ...(customCreation ? {
            template,
            clip_audio_mode: clipAudioMode,
            footage_fill_mode: footageFillMode,
            custom_fill_mode: customFillMode ?? normalizeCustomFillMode(result.draft.custom_fill_mode, footageFillMode),
          } : { template: undefined }),
        });
        if (!review) {
          draftId.current = requestId;
          setEditorFeedback({ kind: "error", message: result.message, detail: result.note });
        }
        return;
      }
      setFeedback({ kind: "success", message: result.message, detail: result.note });
      void refresh(true);
    });
  }

  async function saveDraft() {
    if (!draft) return;
    await action("save", async () => {
      if (!draft.title.trim() || !draft.scenes.length || draft.scenes.some((scene) => !scene.narration.trim())) {
        throw new Error("Add a title and narration for every scene.");
      }
      if (draft.podcast_mode === true && !draft.description.trim()) {
        throw new Error("Add a Podcast description before rendering.");
      }
      if (!Number.isInteger(draft.duration_seconds) || draft.duration_seconds < 60 ||
          (draft.podcast_mode !== true && draft.duration_seconds > MAX_VIDEO_SECONDS)) {
        throw new Error(`Set a target duration between 1 and ${MAX_VIDEO_MINUTES} minutes.`);
      }
      if (draft.podcast_mode === true && draft.podcast_script_mode === "uploaded_audio" && (!draft.podcast_source_key || !draft.podcast_source_key.startsWith("podcasts/"))) {
        throw new Error("Select an uploaded podcast audio file or switch to Dual-Host Kokoro script synthesis.");
      }
      if (draft.custom_creation === true && draft.podcast_mode !== true && normalizeCustomFillMode(draft.custom_fill_mode, draft.footage_fill_mode) === "strict_manual") {
        const missing = unassignedStrictManualScenes(draft.scenes);
        if (missing.length) {
          throw new Error(`Assign an R2 asset to scene(s) ${missing.join(", ")} before rendering in Strict manual mode.`);
        }
      }
      const result = await post<RenderResult>("/api/render", { ...draft, requestId: draftId.current });
      setDraft(null);
      setFeedback({ kind: "success", message: result.message, detail: result.note });
      void refresh(true);
    }, true);
  }

  async function regenerate() {
    if (!draft) return;
    await action("regenerate", async () => {
      const aiFields = draft.ai_cinema_mode === true ? {
        ai_cinema_mode: true,
        ai_video_tier: draft.ai_video_tier,
        ai_strategy: draft.ai_strategy,
        ai_style_bible: draft.ai_style_bible,
        ai_fallback_on_cap: draft.ai_fallback_on_cap,
        ai_include_presenter: draft.ai_include_presenter,
      } : {};
      const podcastFields = draft.podcast_mode === true ? {
        host_a_voice: draft.host_a_voice,
        host_b_voice: draft.host_b_voice,
        podcast_cutaway_mode: draft.podcast_cutaway_mode || "verified_and_pixabay",
        podcast_display_mode: draft.podcast_display_mode || "showcase_panel",
        podcast_script_mode: draft.podcast_script_mode || "dual_kokoro",
      } : {};
      const result = await post<GenerateResult>("/api/generate", { prompt: topic || draft.title, duration: draft.duration_seconds, format: draft.format,
        thumbnail_mode: draft.thumbnail_mode || "brand",
        custom_creation: draft.custom_creation === true, podcast_mode: draft.podcast_mode === true,
        custom_fill_mode: draft.custom_fill_mode, footage_fill_mode: draft.footage_fill_mode,
        skip_source_verification: draft.custom_creation === true || draft.ai_cinema_mode === true || draft.podcast_mode === true,
        ...podcastFields, ...aiFields });
      edit({ ...aiFields, ...normalizeDraft(result.draft), ...podcastFields, thumbnail_mode: draft.thumbnail_mode || "brand", custom_creation: draft.custom_creation === true, podcast_mode: draft.podcast_mode === true,
        custom_fill_mode: draft.custom_fill_mode, footage_fill_mode: draft.footage_fill_mode });
      setEditorFeedback({ kind: "success", message: "Script regenerated." });
    }, true);
  }

  async function retry(video: StudioVideo, publish = false, publishAt?: string) {
    return action(video.id, async () => {
      const result = await post<RenderResult>("/api/render", { id: video.id, ...(publish ? { action: "publish", approved: true, publishAt, previewVersion: video.render_version, checkedYouTube: video.publish_status === "upload_uncertain" } : {}) });
      if (result.video) updateVideo(result.video);
      setFeedback({ kind: "success", message: result.message, detail: result.note });
      void refresh(true);
    });
  }

  async function cancelRender(video: StudioVideo) {
    return action(video.id, async () => {
      const result = await post<RenderResult>("/api/render", { id: video.id, action: "cancel" });
      if (result.video) updateVideo(result.video);
      setFeedback({ kind: "success", message: result.message });
      void refresh(true);
    });
  }

  async function revise(video: StudioVideo, input: RevisionInput) {
    return action(video.id, async () => {
      const result = await post<RenderResult>("/api/revise", { id: video.id, ...input });
      setFeedback({ kind: "success", message: result.message, detail: result.note });
      void refresh(true);
    });
  }

  async function retryThumbnail(video: StudioVideo) {
    return action(video.id, async () => {
      const result = await post<RenderResult>("/api/render", { id: video.id, action: "retry_thumbnail" });
      setFeedback({ kind: "success", message: result.message });
      void refresh(true);
    });
  }

  async function changePromotion(video: StudioVideo, decision: "start" | "finish" | "skip") {
    return action(video.id, async () => {
      const result = await post<RenderResult>("/api/promotion", { id: video.id, action: decision });
      if (result.video) updateVideo(result.video);
      setFeedback({ kind: "success", message: result.message, detail: result.note });
      void refresh(true);
      if (decision !== "start") void refreshStorage();
    });
  }

  async function deleteVideo(video: StudioVideo) {
    return action(video.id, async () => {
      const result = await request<{ message: string; deletedId: string; objectsDeleted: number; bytesReclaimed: number }>(
        "/api/videos?id=" + encodeURIComponent(video.id), { method: "DELETE" });
      const reclaimed = result.bytesReclaimed > 0 ? " Freed " + (result.bytesReclaimed / 1048576).toFixed(1) + " MiB." : "";
      setFeedback({ kind: "success", message: "Video deleted from Studio.", detail: result.message + reclaimed });
      await Promise.all([refresh(true), refreshStorage()]);
    });
  }

  return (
    <div className="studio">
      <a className="skip-link" href="#workspace">Skip to workspace</a>
      <header className="studio-header">
        <div className="header-inner">
          <Brand />
          <nav className="workspace-nav" aria-label="Workspace navigation">
            {([['create', 'Create'], ['queue', 'Queue'], ['briefing', 'Briefing'], ['assets', 'Assets'], ['overview', 'Overview']] as const).map(([value, label]) => <button type="button" key={value} className={mobileSection === value ? "active" : ""} onClick={() => setMobileSection(value)}>{label}</button>)}
          </nav>
          <div className="account">
            <button className="button button-quiet theme-toggle" type="button" onClick={() => setTheme(value => value === "dark" ? "light" : "dark")} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`} title={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}>{theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}<span>{theme === "dark" ? "Light" : "Dark"}</span></button>
            {install && <button className="button button-quiet install-button" onClick={install}>Install app</button>}
            <button className="button button-quiet" title={user.email} onClick={() => void action("sign-out", signOut)} disabled={busy === "sign-out"}>Sign out</button>
          </div>
        </div>
      </header>
      <aside className="studio-sidebar" aria-label="Studio navigation">
        <Brand />
        <nav>{([['create', 'Create'], ['queue', 'Queue'], ['briefing', 'Briefing'], ['assets', 'Assets'], ['overview', 'Overview']] as const).map(([value, label]) => <button type="button" key={value} className={mobileSection === value ? "active" : ""} onClick={() => setMobileSection(value)}>{label}</button>)}</nav>
        <span className="sidebar-credit">Modal AI · $26.50 cap</span>
      </aside>
      <main className="workspace" id="workspace">
        <section className="workspace-heading" hidden={mobileSection === "create" || mobileSection === "queue"}>
          <div><h1>{sectionCopy[mobileSection].title}</h1><p>{mobileSection === "create" ? `${sectionCopy.create.description} Current mode: ${modeLabel}.` : sectionCopy[mobileSection].description}</p></div>
          {mobileSection !== "create" && <button type="button" className="button button-primary" onClick={() => setMobileSection("create")}><Plus size={17} /> New production</button>}
        </section>
        <Notice feedback={feedback} dismiss={() => setFeedback(null)} />
        <section className="workspace-view" hidden={mobileSection !== "overview"}>
          <StudioOverview quota={data?.quota} storage={storage} storageLoading={storageLoading} error={!!error} busy={busy} aiBudget={aiBudget} aiBudgetError={aiBudgetError}
            videos={data?.videos ?? []} downloadingId={downloadingId} onDownload={(video, variant) => void downloadVideo(video, variant)} request={request}
            refreshStorage={() => void refreshStorage()} cleanup={() => void action("cleanup", async () => {
              const result = await request<{ message: string }>("/api/storage", { method: "POST" });
              setFeedback({ kind: "success", message: result.message });
            })} />
        </section>
        <section className="workspace-view" hidden={mobileSection !== "assets"}>
          <div className="assets-subnav" role="group" aria-label="Asset library views">
            <button type="button" aria-pressed={assetsTab === "podcast"} onClick={() => setAssetsTab("podcast")}>
              Podcast Assets
            </button>
            <button type="button" aria-pressed={assetsTab === "r2"} onClick={() => setAssetsTab("r2")}>
              Studio R2 Files
            </button>
          </div>
          <div hidden={assetsTab !== "podcast"}>
            <PodcastAssetVault request={request} onCountsChange={rememberPodcastAssetCounts} />
          </div>
          <div hidden={assetsTab !== "r2"}>
            <R2AssetManager request={request} onAssets={rememberAssets} onCreatePodcast={createPodcastFromAsset} onDownloadRender={downloadRenderAsset} />
          </div>
        </section>
        <section className="workspace-view" hidden={mobileSection !== "briefing"}><div className="panel briefing-shortcut"><Newspaper size={24} /><div><h2>Daily Briefing</h2><p>Choose a researched story, verify its sources, and send it to Create.</p></div><Link className="button button-primary" href="/briefing">Open briefing</Link></div></section>
        <section className="workspace-view" hidden={mobileSection !== "create"}>
          <Composer id="compose" busy={busy === "generate"} disabled={busy !== null} generate={generate} onWorkflowModeChange={setWorkflowMode} onOpenPodcastVault={() => { setAssetsTab("podcast"); setMobileSection("assets"); }} verifiedPodcastAssetsCount={verifiedPodcastAssetsCount} edit={(next, notes) => { setTopic(""); importFull(next, notes); }} enrich={async (draft, notes) => post<{draft: Draft; notes: string[]}>("/api/import", {draft, notes})} />
        </section>
        <section className="workspace-view" hidden={mobileSection !== "queue"}>
          <ProductionQueue
            videos={data?.videos ?? []} loading={!data && !error}
            error={error} refreshing={refreshing} refresh={() => void refresh(true)}
            busy={busy} retry={retry} cancelRender={cancelRender} retryThumbnail={retryThumbnail} deleteVideo={deleteVideo} downloadVideo={downloadVideo} downloadingId={downloadingId} changePromotion={changePromotion} revise={revise} feedback={feedback} createShort={(next) => { setTopic(""); setMobileSection("create"); edit(next); }} reuse={(video) => { setTopic(""); setMobileSection("create"); edit(normalizeDraft(video)); }}
          />
        </section>
      </main>
      <nav className="mobile-bottom-nav" aria-label="Studio navigation">{([["create", Clapperboard, "Create"], ["queue", Film, "Queue"], ["briefing", Newspaper, "Briefing"], ["assets", FolderOpen, "Assets"], ["overview", BarChart3, "Overview"]] as const).map(([value, Icon, label]) => <button type="button" key={value} className={mobileSection === value ? "active" : ""} onClick={() => setMobileSection(value)}><Icon size={19} /><span>{label}</span></button>)}</nav>
      <footer className="studio-footer"><span>LenxiQ Studio</span><PolicyLinks /></footer>
      {draft && <SceneEditor draft={draft} assets={r2Assets} change={setDraft} busy={busy} close={() => setDraft(null)}
        save={() => void saveDraft()} regenerate={() => void regenerate()} feedback={editorFeedback} request={request} />}
    </div>
  );
}

export default function Home() {
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [install, setInstall] = useState<InstallEvent | null>(null);
  const supabase = getSupabaseClient();

  useEffect(() => {
    if (!supabase) return;
    const { data } = supabase.auth.onAuthStateChange((_event, session) => setUser(session?.user ?? null));
    return () => data.subscription.unsubscribe();
  }, [supabase]);

  useEffect(() => {
    function onInstall(event: Event) {
      event.preventDefault();
      setInstall(event as InstallEvent);
    }
    function onInstalled() { setInstall(null); }
    window.addEventListener("beforeinstallprompt", onInstall);
    window.addEventListener("appinstalled", onInstalled);
    const hadController = "serviceWorker" in navigator && Boolean(navigator.serviceWorker.controller);
    const onControllerChange = () => { if (hadController) window.location.reload(); };
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.addEventListener("controllerchange", onControllerChange);
      void navigator.serviceWorker.register("/sw.js")
        .then((registration) => registration.update())
        .catch(() => undefined);
    }
    return () => {
      window.removeEventListener("beforeinstallprompt", onInstall);
      window.removeEventListener("appinstalled", onInstalled);
      if ("serviceWorker" in navigator) navigator.serviceWorker.removeEventListener("controllerchange", onControllerChange);
    };
  }, []);

  if (supabase && user === undefined) return <main className="startup"><Brand /><p role="status"><LoaderCircle className="spinner" size={18} /> Opening workspace…</p></main>;
  if (!supabase || !user) return <SignIn supabase={supabase} />;
  return <Workspace key={user.id} user={user} install={install ? () => { void install.prompt().finally(() => setInstall(null)); } : null}
    signOut={async () => { const { error } = await supabase.auth.signOut(); if (error) throw error; }} />;
}
