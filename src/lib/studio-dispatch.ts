import { readUpstreamErrorDetail } from "./studio-env.ts";

export type StudioWorkflow = "studio_worker.yml" | "nightly_research.yml" | "studio_maintenance.yml";
const base = "https://api.github.com/repos/lenchingozi2-web/yt-automation-agent/actions/workflows/";

/** GitHub requires a User-Agent, including requests originating in Workers. */
export async function dispatchWorkflow(token: string, workflow: StudioWorkflow,
  inputs?: Record<string, string>, request: typeof fetch = fetch, skipActive = false) {
  if (!token.trim()) throw new Error("Studio worker dispatch is not configured.");
  const headers = { Accept: "application/vnd.github+json", Authorization: "Bearer " + token.trim(),
    "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json", "User-Agent": "LenxiQ-Studio" };
  if (skipActive) {
    for (const status of ["in_progress", "queued"]) {
      const active = await request(base + workflow + "/runs?branch=main&status=" + status + "&per_page=1", {
        headers, cache: "no-store", signal: AbortSignal.timeout(8000),
      });
      if (!active.ok) {
        const detail = await readUpstreamErrorDetail(active);
        throw new Error("Studio worker status failed: HTTP " + active.status + (detail ? ": " + detail : ""));
      }
      const runs = await active.json() as { workflow_runs?: unknown[] };
      if (runs.workflow_runs?.length) return { dispatched: false, active: true };
    }
  }
  const response = await request(base + workflow + "/dispatches", {
    method: "POST", headers, body: JSON.stringify({ ref: "main", ...(inputs ? { inputs } : {}) }),
    cache: "no-store", signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) {
    const detail = await readUpstreamErrorDetail(response);
    throw new Error("Studio worker dispatch failed: HTTP " + response.status + (detail ? ": " + detail : ""));
  }
  return { dispatched: true, active: false };
}

/** Fire a lightweight GitHub Actions repository_dispatch event (e.g. jarvis_wakeup). */
export async function dispatchRepositoryEvent(
  token: string,
  eventType: string,
  clientPayload: Record<string, unknown> = {},
  request: typeof fetch = fetch,
) {
  if (!token.trim()) throw new Error("Studio worker dispatch is not configured.");
  const response = await request(
    "https://api.github.com/repos/lenchingozi2-web/yt-automation-agent/dispatches",
    {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: "Bearer " + token.trim(),
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "LenxiQ-Studio",
      },
      body: JSON.stringify({ event_type: eventType, client_payload: clientPayload }),
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    },
  );
  if (!response.ok) {
    const detail = await readUpstreamErrorDetail(response);
    throw new Error("Repository dispatch failed: HTTP " + response.status + (detail ? ": " + detail : ""));
  }
  return { dispatched: true, eventType };
}

/** Non-throwing repository_dispatch for render/quota wakeups: logs and returns false when unconfigured or failed. */
export async function safeDispatchRepositoryEvent(
  token: string,
  eventType: string,
  clientPayload: Record<string, unknown> = {},
  request: typeof fetch = fetch,
): Promise<boolean> {
  if (!token.trim()) {
    console.log(JSON.stringify({ event: "jarvis-dispatch-skipped", eventType, reason: "GH_DISPATCH_TOKEN not configured" }));
    return false;
  }
  try {
    await dispatchRepositoryEvent(token.trim(), eventType, clientPayload, request);
    return true;
  } catch (error) {
    console.warn("[jarvis dispatch] deferred:", eventType, error instanceof Error ? error.message : "unknown");
    return false;
  }
}
