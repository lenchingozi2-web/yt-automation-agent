import { NextResponse } from "next/server";
import {
  getMcpDailyJobUsage,
  isMcpConfigured,
  isMissingPhase4TableError,
  type ChannelOptimizationProposal,
  type McpAuditLogRow,
} from "@/src/lib/studio-mcp";
import { errorResponse, statusFor, studioContext } from "@/src/lib/studio-server";
import { getYouTubeConnectionStatus } from "@/src/lib/studio-youtube";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const { client, userEmail } = await studioContext(request);
    const owner = userEmail.trim().toLowerCase();
    const url = new URL(request.url);
    const statusFilter = (url.searchParams.get("status") || "").trim().toLowerCase();
    const verifyYouTube = url.searchParams.get("verify_youtube") === "1";

    const [daily, youtube, proposalsRes, logsRes] = await Promise.all([
      getMcpDailyJobUsage(client, owner),
      getYouTubeConnectionStatus(fetch, { verifyToken: verifyYouTube }),
      (() => {
        let q = client
          .from("channel_optimization_proposals")
          .select("*")
          .eq("owner_email", owner)
          .order("created_at", { ascending: false })
          .limit(50);
        if (["pending", "approved", "applied", "dismissed", "failed"].includes(statusFilter)) {
          q = q.eq("status", statusFilter);
        }
        return q;
      })(),
      client
        .from("mcp_audit_logs")
        .select("id,tool_name,status,summary,created_at")
        .eq("owner_email", owner)
        .order("created_at", { ascending: false })
        .limit(10),
    ]);

    let migrationNeeded = daily.migration_needed;
    let proposals: ChannelOptimizationProposal[] = [];
    if (proposalsRes.error) {
      if (isMissingPhase4TableError(proposalsRes.error)) {
        migrationNeeded = true;
      } else {
        throw proposalsRes.error;
      }
    } else {
      proposals = (proposalsRes.data || []) as ChannelOptimizationProposal[];
      // Sort pending first, then newest.
      proposals.sort((a, b) => {
        if (a.status === "pending" && b.status !== "pending") return -1;
        if (a.status !== "pending" && b.status === "pending") return 1;
        return String(b.created_at).localeCompare(String(a.created_at));
      });
    }

    const recentCalls: Pick<McpAuditLogRow, "id" | "tool_name" | "status" | "summary" | "created_at">[] =
      !logsRes.error && Array.isArray(logsRes.data)
        ? (logsRes.data as Pick<McpAuditLogRow, "id" | "tool_name" | "status" | "summary" | "created_at">[])
        : [];
    if (logsRes.error && isMissingPhase4TableError(logsRes.error)) {
      migrationNeeded = true;
    }

    return NextResponse.json(
      {
        ok: true,
        mcp: {
          configured: isMcpConfigured(),
          endpoint_path: "/api/mcp",
          daily_jobs_used: daily.used,
          daily_jobs_limit: daily.limit,
          recent_calls: recentCalls,
        },
        youtube,
        proposals,
        pending_count: proposals.filter((p) => p.status === "pending").length,
        migration_needed: migrationNeeded,
      },
      { headers: { "Cache-Control": "no-store, max-age=0" } },
    );
  } catch (error) {
    return NextResponse.json(errorResponse(error, "jarvis_proposals_list"), {
      status: statusFor(error),
      headers: { "Cache-Control": "no-store" },
    });
  }
}
