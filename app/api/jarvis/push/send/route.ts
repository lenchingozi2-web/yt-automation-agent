import { NextResponse } from "next/server";
import type { SupabaseClient } from "@supabase/supabase-js";
import { errorResponse, serviceRoleClient, statusFor, studioContext } from "@/src/lib/studio-server";
import { runtimeEnv } from "@/src/lib/studio-env";
import { jarvisPushConfigured, sendJarvisPushToAll, type PushSubscriptionRow } from "@/src/lib/jarvis-push";

export const dynamic = "force-dynamic";

/**
 * Auth: signed-in Studio owner (studioContext) OR server-to-server shared secret
 * (JARVIS_PUSH_TOKEN, falling back to LENXIQ_MCP_TOKEN) used by jarvis/orchestrator.py.
 */
async function authorizedClient(request: Request): Promise<SupabaseClient> {
  const bearer = /^Bearer\s+(.+)$/i.exec(request.headers.get("authorization") || "")?.[1]?.trim();
  const shared = (runtimeEnv("JARVIS_PUSH_TOKEN") || runtimeEnv("LENXIQ_MCP_TOKEN")).trim();
  if (shared && bearer && bearer === shared) return serviceRoleClient();
  return (await studioContext(request)).client;
}

export async function POST(request: Request) {
  try {
    const client = await authorizedClient(request);
    const body = await request.json().catch(() => ({})) as {
      alert_id?: string; severity?: string; title?: string; body?: string; spoken_summary?: string;
      action_url?: string | null; url?: string;
    };
    if (!jarvisPushConfigured()) {
      console.log(JSON.stringify({ event: "jarvis-push-skipped", reason: "VAPID keys not configured" }));
      return NextResponse.json({ ok: false, skipped: true, reason: "Web Push is not configured yet (set VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY)." }, { status: 202 });
    }
    let title = (body.title || "").trim();
    let text = (body.body || body.spoken_summary || "").trim();
    const alertId = (body.alert_id || "").trim();
    if (alertId && (!title || !text)) {
      const { data, error } = await client.from("jarvis_alerts").select("id,title,spoken_summary,action_url").eq("id", alertId).maybeSingle();
      if (error) throw error;
      if (data) {
        title = title || String(data.title || "");
        text = text || String(data.spoken_summary || "");
      }
    }
    if (!title) title = "Jarvis alert";
    if (!text) text = "Boss Lenchi, there is a Jarvis update.";
    const url = body.url || (alertId ? `/?jarvisAlert=${encodeURIComponent(alertId)}` : "/");
    const { data: subscriptions, error } = await client
      .from("jarvis_push_subscriptions")
      .select("endpoint,p256dh,auth");
    if (error) throw error;
    const rows = (subscriptions || []) as PushSubscriptionRow[];
    const result = await sendJarvisPushToAll(rows, { title, body: text, alert_id: alertId || undefined, url }, async (endpoint) => {
      await client.from("jarvis_push_subscriptions").delete().eq("endpoint", endpoint);
    });
    return NextResponse.json({ ok: true, ...result, recipients: rows.length });
  } catch (error) {
    return NextResponse.json(errorResponse(error, "jarvis_push_send"), { status: statusFor(error) });
  }
}
