import test from "node:test";
import assert from "node:assert/strict";
import { scheduledJarvisWakeup } from "../src/lib/studio-schedule.ts";
import { normalizeDraft } from "../src/lib/studio.ts";

test("normalizeDraft preserves podcast-assets thumbnail_asset_key and jarvis_ticket_id", () => {
  const draft = normalizeDraft({
    title: "Anatomical Pathology Ep 1",
    thumbnail_asset_key: "podcast-assets/ap/slide-01.png",
    jarvis_ticket_id: "jrv-2026-12-31-podcast_1",
    scenes: [{ scene_number: 1, narration: "Caseous necrosis is classic in tuberculosis." }],
  });
  assert.equal(draft.thumbnail_asset_key, "podcast-assets/ap/slide-01.png");
  assert.equal(draft.jarvis_ticket_id, "jrv-2026-12-31-podcast_1");
});

test("scheduledJarvisWakeup dispatches jarvis_wakeup once and stamps jarvis_wakeup_sent_at", async () => {
  const calls: { url: string; method: string; body?: string }[] = [];
  const fakeFetch: typeof fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method || "GET";
    const body = typeof init?.body === "string" ? init.body : undefined;
    calls.push({ url, method, body });
    if (method === "GET" && url.includes("/rest/v1/videos?")) {
      return new Response(JSON.stringify([{
        id: "11111111-1111-1111-1111-111111111111",
        status: "completed",
        scenes: [{ scene_number: 1, narration: "Test", _studio: { jarvis_ticket_id: "jrv-2026-12-31-podcast_1" } }],
      }]), { status: 200 });
    }
    return new Response(null, { status: 204 });
  };
  const res = await scheduledJarvisWakeup(
    { url: "https://example.supabase.co", key: "sb_secret_test", token: "ghp_test" },
    fakeFetch,
    new Date("2026-12-31T10:00:00Z"),
  );
  assert.equal(res.woken, true);
  assert.equal(res.count, 1);
  assert.ok(calls.some((c) => c.method === "PATCH" && c.body?.includes("jarvis_wakeup_sent_at")));
  assert.ok(calls.some((c) => c.url.endsWith("/dispatches") && c.body?.includes("jarvis_wakeup")));
});
