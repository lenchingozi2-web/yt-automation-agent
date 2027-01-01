import { dispatchRepositoryEvent, dispatchWorkflow, safeDispatchRepositoryEvent } from "./studio-dispatch.ts";
import { readUpstreamErrorDetail } from "./studio-env.ts";
/** token = workflow_dispatch token (Actions RW); dispatchToken = repository_dispatch token (falls back to token). */
type ResearchSchedule = { url: string; key: string; token: string; dispatchToken?: string };
type BriefingRow = { briefing_date: string; topic_area: string; references: string[]; research_ready: boolean };
export const lagosDay = (now: Date) => new Date(now.getTime() + 3600_000).toISOString().slice(0, 10);
export function freshBriefing(rows: BriefingRow[], today: string) {
  const beats = new Set(rows.filter(row => row.briefing_date === today && row.research_ready === true && new Set(row.references ?? []).size >= 2).map(row => row.topic_area));
  return ["health", "education", "intelligence"].every(beat => beats.has(beat));
}

/** Two tiny daily freshness reads. Heavy research stays on the existing Actions worker. */
export async function scheduledResearch(config: ResearchSchedule, now = new Date(), request: typeof fetch = fetch) {
  if (!config.url || !config.key || !config.token) throw new Error("Daily research schedule is missing its configuration.");
  const headers: Record<string, string> = { apikey: config.key };
  if (!config.key.startsWith("sb_secret_")) headers.Authorization = "Bearer " + config.key;
  const response = await request(config.url.replace(/\/$/, "") + "/rest/v1/research_ideas?select=briefing_date,topic_area,references,research_ready&order=briefing_date.desc&limit=3", {
    headers, signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) {
    const detail = await readUpstreamErrorDetail(response);
    throw new Error("Daily research freshness check failed: HTTP " + response.status + (detail ? ": " + detail : ""));
  }
  if (freshBriefing(await response.json() as BriefingRow[], lagosDay(now))) return { dispatched: false, fresh: true };
  await dispatchWorkflow(config.token, "nightly_research.yml", { preview_only: "false" }, request);
  console.log(JSON.stringify({ event: "daily-research-dispatched", day: lagosDay(now) }));
  return { dispatched: true, fresh: false };
}

/** Tiny projections recover missed dispatches; no scripts, video files or speech models are downloaded. */
export async function scheduledQueue(config: ResearchSchedule, request: typeof fetch = fetch) {
  if (!config.url || !config.key || !config.token) throw new Error("Studio queue recovery is missing its configuration.");
  const headers: Record<string, string> = { apikey: config.key };
  if (!config.key.startsWith("sb_secret_")) headers.Authorization = "Bearer " + config.key;
  const read = async (query: string) => {
    const result = await request(config.url.replace(/\/$/, "") + "/rest/v1/videos?" + query, {
      headers, signal: AbortSignal.timeout(10_000),
    });
    if (!result.ok) {
      const detail = await readUpstreamErrorDetail(result);
      throw new Error("Studio queue recovery read failed: HTTP " + result.status + (detail ? ": " + detail : ""));
    }
    return await result.json() as { id: string }[];
  };
  let work = await read("select=id&status=in.(pending,rendering)&limit=1");
  if (!work.length) work = await read("select=id&status=eq.completed&scenes->0->_studio->>publish_approved_at=not.is.null&or=(scenes->0->_studio->>publish_requested.eq.true,scenes->0->_studio->>publish_status.in.(pending,retry,uploading),scenes->0->_studio->>thumbnail_publish_status.in.(pending,retry))&limit=1");
  if (!work.length) return { dispatched: false, active: false };
  // The Python probe retains approval, backoff, credential and duplicate-upload checks.
  return dispatchWorkflow(config.token, "studio_worker.yml", undefined, request, true);
}

/** Lightweight completion wake-up: fire repository_dispatch `jarvis_wakeup` once per finished Jarvis job. */
export async function scheduledJarvisWakeup(config: ResearchSchedule, request: typeof fetch = fetch, now = new Date()) {
  if (!config.url || !config.key || !config.token) return { woken: false, count: 0 };
  const headers: Record<string, string> = { apikey: config.key, "Content-Type": "application/json" };
  if (!config.key.startsWith("sb_secret_")) headers.Authorization = "Bearer " + config.key;
  const query = "select=id,status,scenes&status=in.(completed,failed)&scenes->0->_studio->>jarvis_ticket_id=not.is.null&scenes->0->_studio->>jarvis_wakeup_sent_at=is.null&limit=5";
  const res = await request(config.url.replace(/\/$/, "") + "/rest/v1/videos?" + query, {
    headers, signal: AbortSignal.timeout(10_000),
  });
  if (!res.ok) return { woken: false, count: 0 };
  const rows = await res.json() as { id: string; status: string; scenes: unknown }[];
  if (!rows.length) return { woken: false, count: 0 };

  const ticketIds: string[] = [];
  const completed: { ticketId: string; videoId: string }[] = [];
  const failed: { ticketId: string; videoId: string }[] = [];
  for (const row of rows) {
    const scenes = typeof row.scenes === "string" ? JSON.parse(row.scenes) : row.scenes;
    if (!Array.isArray(scenes) || !scenes[0]?._studio) continue;
    const meta = scenes[0]._studio as Record<string, unknown>;
    if (typeof meta.jarvis_ticket_id === "string") {
      ticketIds.push(meta.jarvis_ticket_id);
      (row.status === "failed" ? failed : completed).push({ ticketId: meta.jarvis_ticket_id, videoId: row.id });
    }
    const updated = [{ ...scenes[0], _studio: { ...meta, jarvis_wakeup_sent_at: now.toISOString() } }, ...scenes.slice(1)];
    const patchUrl = config.url.replace(/\/$/, "") + `/rest/v1/videos?id=eq.${encodeURIComponent(row.id)}&scenes->0->_studio->>jarvis_wakeup_sent_at=is.null`;
    await request(patchUrl, {
      method: "PATCH",
      headers,
      body: JSON.stringify({ scenes: typeof row.scenes === "string" ? JSON.stringify(updated) : updated }),
      signal: AbortSignal.timeout(10_000),
    });
  }
  if (!ticketIds.length) return { woken: false, count: 0 };
  const repoToken = config.dispatchToken || config.token;
  await dispatchRepositoryEvent(repoToken, "jarvis_wakeup", { ticket_ids: ticketIds, triggered_at: now.toISOString() }, request);
  console.log(JSON.stringify({ event: "jarvis-wakeup-dispatched", count: ticketIds.length, ticketIds }));
  // Phase 2B: dedicated render outcome events for the Jarvis orchestrator (non-throwing).
  if (completed.length) {
    await safeDispatchRepositoryEvent(repoToken, "render_completed", {
      ticket_ids: completed.map((item) => item.ticketId), video_ids: completed.map((item) => item.videoId), triggered_at: now.toISOString(),
    }, request);
  }
  if (failed.length) {
    await safeDispatchRepositoryEvent(repoToken, "render_failed", {
      ticket_ids: failed.map((item) => item.ticketId), video_ids: failed.map((item) => item.videoId), triggered_at: now.toISOString(),
    }, request);
  }
  return { woken: true, count: ticketIds.length, ticketIds };
}
