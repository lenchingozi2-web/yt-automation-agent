"use client";

import { useCallback, useEffect, useState } from "react";
import { Bot, Check, CheckCircle2, Copy, ExternalLink, LoaderCircle, RefreshCw, Sparkles, Tv, X } from "lucide-react";
import type { ChannelOptimizationProposal, ChannelProposalType } from "../../src/lib/studio-mcp";
import type { YouTubeConnectionStatus } from "../../src/lib/studio-youtube";
import { toSafeMessage } from "../../src/lib/studio";
import { JarvisAlerts } from "./jarvis-alerts";

type JarvisDashboardResponse = {
  ok: true;
  mcp: {
    configured: boolean;
    endpoint_path: string;
    daily_jobs_used: number;
    daily_jobs_limit: number;
    recent_calls: { id: string; tool_name: string; status: string; summary: string; created_at: string }[];
  };
  youtube: YouTubeConnectionStatus;
  proposals: ChannelOptimizationProposal[];
  pending_count: number;
  migration_needed: boolean;
};

type Props = {
  request: <T>(path: string, init?: RequestInit) => Promise<T>;
};

const TYPE_LABELS: Record<ChannelProposalType, string> = {
  title_swap: "Title Swap",
  thumbnail_swap: "Thumbnail Swap",
  description_update: "Description",
  hook_improvement: "Hook Critique",
  next_topic_plan: "Next Topic",
};

function isLiveAction(proposal: ChannelOptimizationProposal): boolean {
  if (!proposal.video_id) return false;
  if (proposal.proposal_type === "title_swap" || proposal.proposal_type === "description_update") return true;
  if (proposal.proposal_type === "thumbnail_swap") {
    const key = proposal.suggested_changes?.thumbnail_r2_key;
    return typeof key === "string" && key.trim().length > 0;
  }
  return false;
}

export function JarvisPanel({ request }: Props) {
  const [data, setData] = useState<JarvisDashboardResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [filter, setFilter] = useState<"pending" | "all">("pending");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async (verifyYoutube = false) => {
    setLoading(true);
    setError("");
    try {
      const res = await request<JarvisDashboardResponse>(
        "/api/jarvis/proposals" + (verifyYoutube ? "?verify_youtube=1" : ""),
      );
      setData(res);
    } catch (failure) {
      setError(toSafeMessage(failure, "Could not load Jarvis MCP status."));
    } finally {
      setLoading(false);
    }
  }, [request]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load(false);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const endpointUrl =
    typeof window !== "undefined"
      ? `${window.location.origin}${data?.mcp.endpoint_path || "/api/mcp"}`
      : data?.mcp.endpoint_path || "/api/mcp";

  async function copyEndpoint() {
    try {
      await navigator.clipboard.writeText(endpointUrl);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setNotice("Copy failed. Select and copy the URL manually.");
    }
  }

  async function decide(proposal: ChannelOptimizationProposal, action: "approve" | "dismiss") {
    setBusyId(`${proposal.id}:${action}`);
    setError("");
    setNotice("");
    try {
      const res = await request<{ ok: true; proposal: ChannelOptimizationProposal; message: string }>(
        `/api/jarvis/proposals/${encodeURIComponent(proposal.id)}/${action}`,
        { method: "POST", body: JSON.stringify({}) },
      );
      setNotice(res.message);
      await load(false);
    } catch (failure) {
      setError(toSafeMessage(failure, `Could not ${action} proposal.`));
      await load(false);
    } finally {
      setBusyId(null);
    }
  }

  const proposals = data?.proposals ?? [];
  const visible = filter === "pending"
    ? proposals.filter((item) => item.status === "pending" || item.status === "failed")
    : proposals;

  const mcpBadge = !data
    ? loading
      ? { label: "MCP: Checking…", tone: "neutral" as const }
      : { label: "MCP: Unavailable", tone: "muted" as const }
    : data.mcp.configured
      ? { label: "MCP Configured", tone: "good" as const }
      : { label: "Needs LENXIQ_MCP_TOKEN", tone: "warn" as const };

  const ytBadge = !data
    ? loading
      ? { label: "YouTube: Checking…", tone: "neutral" as const }
      : { label: "YouTube: Unavailable", tone: "muted" as const }
    : !data.youtube.configured
      ? data.youtube.config_issue
        ? { label: "YouTube: Secret format issue", tone: "warn" as const }
        : { label: "YouTube: Worker secret unset", tone: "muted" as const }
      : data.youtube.has_analytics_scope === true
        ? { label: "YouTube Analytics: Active", tone: "good" as const }
        : data.youtube.reconnect_required
          ? { label: "Reconnect YouTube for Analytics", tone: "warn" as const }
          : { label: "YouTube: Connected", tone: "good" as const };

  const showConfigIssueAlert = Boolean(data?.youtube.config_issue);
  const showYoutubeNote = Boolean(
    data?.youtube.note &&
    !(showConfigIssueAlert && !data.youtube.configured && data.youtube.note === data.youtube.config_issue),
  );

  return (
    <section className="resources-panel panel jarvis-panel" aria-labelledby="jarvis-mcp-title">
      <div className="jarvis-header">
        <div className="jarvis-title-group">
          <Bot size={17} aria-hidden="true" />
          <div>
            <h2 id="jarvis-mcp-title">Jarvis / MCP</h2>
            <small>Remote AntiGem &amp; Antigravity automation loop</small>
          </div>
        </div>
        <button
          type="button"
          className="button button-quiet jarvis-refresh"
          disabled={loading}
          onClick={() => void load(true)}
          aria-label="Refresh Jarvis MCP and YouTube Analytics status"
        >
          {loading ? <LoaderCircle size={14} className="spinner" /> : <RefreshCw size={14} />}
          <span>Check</span>
        </button>
      </div>

      <div className="jarvis-status-grid">
        <div className="jarvis-pill-row">
          <span className={`jarvis-pill jarvis-pill-${mcpBadge.tone}`}>
            {mcpBadge.label}
          </span>
          <span className="jarvis-pill jarvis-pill-neutral">
            MCP Jobs: {data ? `${data.mcp.daily_jobs_used} / ${data.mcp.daily_jobs_limit} today` : loading ? "Checking…" : "—"}
          </span>
          <span className={`jarvis-pill jarvis-pill-${ytBadge.tone}`}>
            <Tv size={13} aria-hidden="true" /> {ytBadge.label}
          </span>
        </div>

        {data?.mcp.configured ? (
          <details className="jarvis-endpoint-collapse">
            <summary>MCP Endpoint</summary>
            <div className="jarvis-endpoint-row">
              <code className="jarvis-endpoint-code" title={endpointUrl}>{endpointUrl}</code>
              <button type="button" className="button button-secondary jarvis-copy-btn" onClick={() => void copyEndpoint()}>
                {copied ? <Check size={14} /> : <Copy size={14} />}
                <span>{copied ? "Copied" : "Copy URL"}</span>
              </button>
            </div>
          </details>
        ) : (
          <div className="jarvis-endpoint-row">
            <code className="jarvis-endpoint-code" title={endpointUrl}>{endpointUrl}</code>
            <button type="button" className="button button-secondary jarvis-copy-btn" onClick={() => void copyEndpoint()}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
              <span>{copied ? "Copied" : "Copy URL"}</span>
            </button>
          </div>
        )}

        {showConfigIssueAlert && (
          <p className="jarvis-alert" role="status">
            {data?.youtube.config_issue}
          </p>
        )}

        {showYoutubeNote && data?.youtube.note && (
          <p className="jarvis-note">
            {data.youtube.note}
            {data.youtube.reconnect_url && data.youtube.reconnect_required && (
              <>
                {" "}
                <a href={data.youtube.reconnect_url} target="_blank" rel="noreferrer">
                  OAuth consent URL <ExternalLink size={12} aria-hidden="true" />
                </a>
              </>
            )}
          </p>
        )}

        {data?.migration_needed && (
          <p className="jarvis-alert" role="status">
            Run <code>supabase/migrations/20261229210000_mcp_jarvis_loop.sql</code> in Supabase SQL Editor to enable MCP audit logs &amp; Jarvis approvals.
          </p>
        )}
        {error && <p className="jarvis-alert" role="alert">{error}</p>}
        {notice && <p className="jarvis-success" role="status">{notice}</p>}
      </div>

      <JarvisAlerts request={request} />

      <div className="jarvis-approvals-bar">
        <div className="jarvis-approvals-heading">
          <Sparkles size={15} aria-hidden="true" />
          <span className="jarvis-approvals-heading-text">
            <strong>Pending Approvals ({data?.pending_count ?? 0})</strong>
            <small className="jarvis-section-label">Strategy &amp; Optimization Approvals — channel suggestions, not video renders (see Queue tab)</small>
          </span>
        </div>
        <div className="jarvis-filter-group" role="group" aria-label="Filter optimization proposals">
          <button
            type="button"
            className={filter === "pending" ? "active" : ""}
            onClick={() => setFilter("pending")}
          >
            Pending
          </button>
          <button
            type="button"
            className={filter === "all" ? "active" : ""}
            onClick={() => setFilter("all")}
          >
            All ({proposals.length})
          </button>
        </div>
      </div>

      {visible.length === 0 ? (
        <div className="jarvis-empty">
          {loading
            ? "Loading Jarvis proposals…"
            : filter === "pending"
              ? "No pending Jarvis recommendations. When Jarvis analyzes a published video's retention or proposes a title/thumbnail test, it will appear here for 1-tap approval."
              : "No optimization proposals logged yet."}
        </div>
      ) : (
        <div className="jarvis-proposal-list">
          {visible.map((proposal) => {
            const live = isLiveAction(proposal);
            const isPending = proposal.status === "pending" || proposal.status === "failed";
            const newTitle = typeof proposal.suggested_changes?.new_title === "string"
              ? proposal.suggested_changes.new_title
              : "";
            const altTitles = Array.isArray(proposal.suggested_changes?.alternate_titles)
              ? proposal.suggested_changes.alternate_titles.filter((x): x is string => typeof x === "string")
              : [];
            const thumbNotes = typeof proposal.suggested_changes?.thumbnail_notes === "string"
              ? proposal.suggested_changes.thumbnail_notes
              : "";
            return (
              <article className="jarvis-proposal-card" key={proposal.id}>
                <div className="jarvis-proposal-top">
                  <div className="jarvis-proposal-badges">
                    <span className="jarvis-type-badge">{TYPE_LABELS[proposal.proposal_type] || proposal.proposal_type}</span>
                    <span className={`jarvis-status-badge status-${proposal.status}`}>{proposal.status}</span>
                    {proposal.video_id && (
                      <a
                        className="jarvis-video-link"
                        href={`https://studio.youtube.com/video/${proposal.video_id}/edit`}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {proposal.video_id} ↗
                      </a>
                    )}
                  </div>
                  <h3>{proposal.title}</h3>
                </div>

                <p className="jarvis-proposal-summary">{proposal.summary}</p>
                {proposal.hook_diagnosis && (
                  <p className="jarvis-proposal-detail"><strong>Hook diagnosis:</strong> {proposal.hook_diagnosis}</p>
                )}
                {newTitle && (
                  <p className="jarvis-proposal-detail"><strong>Proposed title:</strong> {newTitle}</p>
                )}
                {altTitles.length > 0 && (
                  <p className="jarvis-proposal-detail"><strong>Test &amp; Compare candidates:</strong> {altTitles.join(" · ")}</p>
                )}
                {thumbNotes && (
                  <p className="jarvis-proposal-detail"><strong>Thumbnail notes:</strong> {thumbNotes}</p>
                )}
                {proposal.expected_impact && (
                  <p className="jarvis-proposal-detail"><strong>Expected impact:</strong> {proposal.expected_impact}</p>
                )}
                {proposal.decision_note && proposal.status !== "pending" && (
                  <p className="jarvis-proposal-detail"><strong>Result:</strong> {proposal.decision_note}</p>
                )}

                {isPending && (
                  <div className="jarvis-proposal-actions">
                    <button
                      type="button"
                      className="button button-primary"
                      disabled={busyId !== null}
                      onClick={() => void decide(proposal, "approve")}
                    >
                      {busyId === `${proposal.id}:approve`
                        ? <LoaderCircle size={14} className="spinner" />
                        : <CheckCircle2 size={14} />}
                      <span>{live ? "Approve & Apply" : "Approve"}</span>
                    </button>
                    <button
                      type="button"
                      className="button button-secondary"
                      disabled={busyId !== null}
                      onClick={() => void decide(proposal, "dismiss")}
                    >
                      {busyId === `${proposal.id}:dismiss`
                        ? <LoaderCircle size={14} className="spinner" />
                        : <X size={14} />}
                      <span>Dismiss</span>
                    </button>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
