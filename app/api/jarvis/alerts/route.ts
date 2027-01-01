import { NextResponse } from "next/server";
import { errorResponse, statusFor, studioContext } from "@/src/lib/studio-server";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  try {
    const { client } = await studioContext(request);
    const id = new URL(request.url).searchParams.get("id")?.trim();
    if (id) {
      const { data, error } = await client.from("jarvis_alerts").select("*").eq("id", id).maybeSingle();
      if (error) throw error;
      return NextResponse.json({ ok: true, alert: data || null }, { headers: { "Cache-Control": "no-store" } });
    }
    const { data, error } = await client.from("jarvis_alerts").select("*").in("status", ["unread", "read"]).order("created_at", { ascending: false }).limit(30);
    if (error) throw error;
    return NextResponse.json({ ok: true, alerts: data || [] }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) { return NextResponse.json(errorResponse(error, "jarvis_alerts_list"), { status: statusFor(error) }); }
}

export async function POST(request: Request) {
  try {
    const { client } = await studioContext(request);
    const body = await request.json() as { subscription?: PushSubscriptionJSON; device_label?: string };
    const sub = body.subscription;
    if (!sub?.endpoint || !sub.keys?.p256dh || !sub.keys?.auth) return NextResponse.json({ error: "Invalid push subscription." }, { status: 400 });
    const { error } = await client.from("jarvis_push_subscriptions").upsert({ endpoint: sub.endpoint, p256dh: sub.keys.p256dh, auth: sub.keys.auth, device_label: String(body.device_label || "Studio PWA").slice(0, 120) }, { onConflict: "endpoint" });
    if (error) throw error;
    return NextResponse.json({ ok: true });
  } catch (error) { return NextResponse.json(errorResponse(error, "jarvis_push_subscription"), { status: statusFor(error) }); }
}

export async function PATCH(request: Request) {
  try {
    const { client } = await studioContext(request);
    const body = await request.json() as { id?: string; reply?: string };
    if (!body.id || !String(body.reply || "").trim()) return NextResponse.json({ error: "Alert ID and reply are required." }, { status: 400 });
    const { error } = await client.from("jarvis_alerts").update({ user_reply: String(body.reply).slice(0, 2000), status: "replied", read_at: new Date().toISOString() }).eq("id", body.id);
    if (error) throw error;
    return NextResponse.json({ ok: true });
  } catch (error) { return NextResponse.json(errorResponse(error, "jarvis_alert_reply"), { status: statusFor(error) }); }
}
