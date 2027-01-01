import { NextResponse } from "next/server";
import { runtimeEnv } from "@/src/lib/studio-env";

export const dynamic = "force-dynamic";

/** Public VAPID key for PushManager.subscribe (safe to expose; the private key never leaves the Worker). */
export async function GET() {
  const publicKey = runtimeEnv("VAPID_PUBLIC_KEY").trim();
  return NextResponse.json(
    { ok: true, publicKey, configured: Boolean(publicKey) },
    { headers: { "Cache-Control": "no-store" } },
  );
}
