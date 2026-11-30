"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ExternalLink, Film, LoaderCircle, RefreshCw } from "lucide-react";
import { getSupabaseClient } from "@/src/lib/supabase";
import { isBriefingSource, toSafeMessage } from "@/src/lib/studio";
import type { ResearchIdea } from "@/src/lib/studio-briefing";
import { VIDEO_DURATION_OPTIONS } from "@/src/lib/studio-limits";
import { Brand, Notice, PolicyLinks, SignIn, type Feedback } from "../components/studio-shell";

type BriefingData = { ideas: ResearchIdea[]; today: string; preparing?: number };
const topicLabels = { health: "Health", education: "Education", intelligence: "Intelligence" };

async function studioRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const { data } = await getSupabaseClient()!.auth.getSession();
  if (!data.session) throw new Error("Your session ended. Sign in again.");
  const response = await fetch(path, {
    ...init, cache: "no-store",
    headers: { Authorization: `Bearer ${data.session.access_token}`, ...(init.body ? { "Content-Type": "application/json" } : {}) },
  });
  const result = await response.json().catch(() => null) as { ok?: unknown; error?: unknown } | null;
  if (!response.ok || result?.ok !== true) throw new Error(toSafeMessage(result?.error, "Studio could not complete the request."));
  return result as T;
}

function Briefing() {
  const [data, setData] = useState<BriefingData | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [loading, setLoading] = useState(true);
  const [duration, setDuration] = useState<number | null>(null);
  const [requesting, setRequesting] = useState(false);
  const [drafting, setDrafting] = useState<string | null>(null);
  const draftLock = useRef(false);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setFeedback(null);
    try {
      const next = await studioRequest<BriefingData>("/api/briefing", { signal });
      if (!signal?.aborted) setData(next);
    } catch (error) {
      if (!signal?.aborted) setFeedback({ kind: "error", message: toSafeMessage(error, "Could not load the briefing.") });
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setTimeout(() => void refresh(controller.signal), 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [refresh]);

  async function requestBriefing() {
    setRequesting(true);
    setFeedback(null);
    try {
      const result = await studioRequest<{ message: string }>("/api/briefing", { method: "POST" });
      setFeedback({ kind: "success", message: result.message });
    } catch (error) {
      setFeedback({ kind: "error", message: toSafeMessage(error, "Could not request a briefing.") });
    } finally {
      setRequesting(false);
    }
  }

  async function draftVideo(idea: ResearchIdea) {
    if (duration === null || !idea.research_ready) return;
    if (draftLock.current) return;
    draftLock.current = true;
    setDrafting(idea.id);
    setFeedback(null);
    try {
      const result = await studioRequest<{ video?: { id: string }; note?: string }>("/api/generate", {
        method: "POST", body: JSON.stringify({ researchIdeaId: idea.id, autoRender: true, duration, format: duration <= 180 ? "9:16" : "16:9" }),
      });
      if (!result.video) throw new Error("The draft was created but Studio could not queue the render. Try again.");
      setData((current) => current && { ...current, ideas: current.ideas.map((row) => row.id === idea.id ? { ...row, status: "queued" } : row) });
      setFeedback({ kind: "success", message: "Video preparation queued from completed daily research. You can close this page and follow progress in the production queue.", detail: result.note });
    } catch (error) {
      // The durable insert may have succeeded even if dispatch or the network timed out.
      // Reconcile against the saved job before offering a retry; story IDs are idempotent.
      try {
        const next = await studioRequest<BriefingData>("/api/briefing");
        setData(next);
        if (next.ideas.some(row => row.id === idea.id && row.status === "queued")) {
          setFeedback({ kind: "success", message: "Research is safely queued. Follow progress in the production queue." });
          return;
        }
      } catch { /* keep the original failure */ }
      const message = toSafeMessage(error, "Could not queue this video.");
      setFeedback({ kind: "error", message: /timeout|timed out|aborted|fetch failed|network/i.test(message)
        ? "The connection timed out before Studio could confirm the queue. Retry this story safely; Studio will not create a duplicate."
        : message });
    } finally {
      draftLock.current = false;
      setDrafting(null);
    }
  }

  const day = data?.ideas[0]?.briefing_date;
  const dateLabel = day ? new Intl.DateTimeFormat("en-GB", { dateStyle: "long", timeZone: "UTC" }).format(new Date(day + "T00:00:00Z")) : "";
  return <div className="studio">
    <a className="skip-link" href="#workspace">Skip to briefing</a>
    <header className="studio-header"><div className="header-inner">
      <Brand />
      <nav aria-label="Workspace"><Link href="/#compose">Create</Link><Link href="/#queue">Production queue</Link><Link href="/briefing" aria-current="page">Daily Briefing</Link></nav>
      <div className="account"><Link className="button button-quiet" href="/"><ArrowLeft size={16} /> Studio</Link></div>
    </div></header>
    <main className="workspace" id="workspace">
      <section className="workspace-heading">
        <div><h1>Daily Briefing</h1><p>Source-checked stories across health, education and intelligence.</p></div>
      </section>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[var(--muted)]">{day === data?.today ? dateLabel : day ? `Today’s briefing is being qualified. Showing ${dateLabel}.` : ""}</p>
        <button className="button button-secondary" onClick={() => void refresh()} disabled={loading || !!drafting}>
          <RefreshCw size={16} className={loading ? "spinner" : undefined} /> Refresh
        </button>
      </div>
      <Notice feedback={feedback} dismiss={() => setFeedback(null)} />
      {loading && !data && <p role="status">Loading briefing…</p>}
      {data && !data.ideas.length && <p className="panel p-5">Studio is finding and qualifying research. Only stories that pass the source and claim checks will appear here.</p>}
      {data && (day !== data.today || (data.preparing ?? 0) > 0) && <button type="button" className="button button-secondary self-start" onClick={() => void requestBriefing()} disabled={requesting || !!drafting}>
        {requesting ? "Starting research…" : "Request today’s briefing"}
      </button>}
      {!!data?.preparing && <p role="status" className="text-sm text-[var(--muted)]">Qualifying {data.preparing} {data.preparing === 1 ? "remaining story" : "remaining stories"}. Unavailable candidates are replaced automatically.</p>}
      {!!data?.ideas.length && <fieldset disabled={!!drafting} className="duration-options grid gap-3">
        <legend className="mb-3">Choose video length before drafting</legend>
        <div className="flex flex-wrap gap-2">
          {VIDEO_DURATION_OPTIONS.map((seconds) => <label key={seconds} className={`button ${duration === seconds ? "button-primary" : "button-secondary"}`}>
            <input type="radio" name="briefing-duration" value={seconds} checked={duration === seconds}
              onChange={() => setDuration(seconds)} required />
            About {seconds / 60} {seconds === 60 ? "minute" : "minutes"}
          </label>)}
        </div>
        <p className="text-sm text-[var(--muted)]">1–3 minutes use portrait. Longer videos use landscape.</p>
      </fieldset>}
      {duration !== null && <p className="text-sm text-[var(--muted)]" role="status">
        Studio will use the saved daily research to write and check your {duration / 60}-minute video, then prepare the render.
      </p>}
      <div className="grid gap-4">
        {data?.ideas.map((idea) => <article key={idea.id} className="panel grid gap-4 p-5 sm:p-6">
          {idea.topic_area && <p className="text-sm text-[var(--accent)]">{topicLabels[idea.topic_area]}</p>}
          <p className="text-sm text-[var(--muted)]">{idea.research_ready ? "Research and claim checks passed · ready for 1–30 minutes" : "Daily research is still being prepared"}</p>
          <h2 className="text-xl font-semibold leading-snug">{idea.title}</h2>
          <p className="text-[var(--muted)]">{idea.hook_summary}</p>
          <ul className="flex flex-wrap gap-x-4 gap-y-2" aria-label="Sources">
            {idea.references.filter(isBriefingSource).map((url, index) => <li key={url}>
              <a className="inline-flex items-center gap-1.5 text-sm text-[var(--accent)] underline-offset-4 hover:underline" href={url} target="_blank" rel="noreferrer">
                {index === 0 ? "Lead report" : `Supporting source ${index}`} <ExternalLink size={13} />
              </a>
            </li>)}
          </ul>
          <div className="flex flex-wrap gap-3">
            {idea.status === "uploaded" ? <a className="button button-secondary" href={"https://www.youtube.com/watch?v=" + idea.youtube_id} target="_blank" rel="noreferrer">Uploaded to YouTube</a> : idea.status === "queued" ? <Link className="button button-secondary" href="/#queue">Open production queue</Link> :
              <button className="button button-primary" onClick={() => void draftVideo(idea)} disabled={!idea.research_ready || duration === null || !!drafting || loading}>
                {drafting === idea.id ? <><LoaderCircle className="spinner" size={17} /> Queueing video…</> : <><Film size={17} /> {duration === null ? "Choose duration above" : `Draft ${duration / 60}-minute video`}</>}
              </button>}
          </div>
        </article>)}
      </div>
    </main>
    <footer className="studio-footer"><span>LenxiQ Studio</span><PolicyLinks /></footer>
  </div>;
}

export default function BriefingPage() {
  const [userId, setUserId] = useState<string | null | undefined>(undefined);
  const supabase = getSupabaseClient();
  useEffect(() => {
    if (!supabase) return;
    const { data } = supabase.auth.onAuthStateChange((_event, session) => setUserId(session?.user.id ?? null));
    return () => data.subscription.unsubscribe();
  }, [supabase]);
  if (supabase && userId === undefined) return <main className="startup"><Brand /><p role="status">Opening briefing…</p></main>;
  if (!supabase || !userId) return <SignIn supabase={supabase} />;
  return <Briefing key={userId} />;
}
