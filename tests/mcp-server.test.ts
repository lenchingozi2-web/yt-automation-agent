import { test } from "node:test";
import assert from "node:assert/strict";
import type { SupabaseClient } from "@supabase/supabase-js";
import {
  MCP_TOOLS,
  MIN_MCP_SCHEDULE_MINUTES,
  approveOptimizationProposal,
  authenticateMcpRequest,
  dismissOptimizationProposal,
  executeMcpTool,
  handleMcpGet as mcpGet,
  handleMcpJsonRpcMessage,
  handleMcpPost as mcpPost,
  parsePodcastDialogueScript,
  resolveMcpOwnerEmail,
} from "../src/lib/studio-mcp.ts";
import {
  YOUTUBE_ANALYTICS_SCOPE,
  YOUTUBE_MANAGE_SCOPE,
  YOUTUBE_UPLOAD_SCOPE,
  buildYouTubeOAuthConsentUrl,
  diagnoseYouTubeTokenConfig,
  extractHookRetention,
  getVideoPerformance,
  getYouTubeConnectionStatus,
} from "../src/lib/studio-youtube.ts";

type TableStore = Record<string, Record<string, unknown>[]>;

/** Lightweight in-memory Supabase query mock supporting chained select/insert/update/eq/gte/order/limit/single/maybeSingle. */
function makeMockDb(initial: TableStore = {}) {
  const store: TableStore = {
    podcast_visual_assets: [],
    mcp_audit_logs: [],
    channel_optimization_proposals: [],
    videos: [],
    studio_upload_history: [],
    modal_usage_ledger: [],
    ...initial,
  };

  function makeBuilder(table: string) {
    let op: "select" | "insert" | "update" = "select";
    let payload: Record<string, unknown> | null = null;
    const filters: ((row: Record<string, unknown>) => boolean)[] = [];
    let rangeBounds: [number, number] | null = null;
    let limitCount = Infinity;
    let wantSingle: "single" | "maybeSingle" | null = null;

    const run = () => {
      const rows = store[table] || (store[table] = []);
      if (op === "insert" && payload) {
        const created = {
          id: payload.id || crypto.randomUUID(),
          created_at: payload.created_at || new Date().toISOString(),
          updated_at: new Date().toISOString(),
          ...payload,
        };
        rows.push(created);
        return { data: wantSingle ? created : [created], error: null };
      }
      const matched = rows.filter((r) => filters.every((fn) => fn(r)));
      if (op === "update" && payload) {
        const updated = matched.map((row) => {
          Object.assign(row, payload, { updated_at: new Date().toISOString() });
          return { ...row };
        });
        if (wantSingle === "single") {
          return updated[0] ? { data: updated[0], error: null } : { data: null, error: { message: "No rows updated" } };
        }
        if (wantSingle === "maybeSingle") {
          return { data: updated[0] || null, error: null };
        }
        return { data: updated, error: null };
      }
      const sliced = rangeBounds
        ? matched.slice(rangeBounds[0], rangeBounds[1] + 1)
        : matched.slice(0, limitCount);
      if (wantSingle === "single") {
        return sliced[0] ? { data: sliced[0], error: null } : { data: null, error: { message: "Row not found" } };
      }
      if (wantSingle === "maybeSingle") {
        return { data: sliced[0] || null, error: null };
      }
      return { data: sliced, error: null };
    };

    const builder: Record<string, unknown> = {
      select() { return builder; },
      insert(value: Record<string, unknown>) { op = "insert"; payload = value; return builder; },
      update(value: Record<string, unknown>) { op = "update"; payload = value; return builder; },
      eq(col: string, val: unknown) { filters.push((row) => row[col] === val); return builder; },
      gte(col: string, val: unknown) { filters.push((row) => String(row[col] || "") >= String(val)); return builder; },
      order() { return builder; },
      range(from: number, to: number) { rangeBounds = [from, to]; return builder; },
      limit(n: number) { limitCount = n; return builder; },
      single() { wantSingle = "single"; return Promise.resolve(run()); },
      maybeSingle() { wantSingle = "maybeSingle"; return Promise.resolve(run()); },
      then(resolve: (value: unknown) => void, reject?: (err: unknown) => void) {
        return Promise.resolve(run()).then(resolve, reject);
      },
    };
    return builder;
  }

  const client = {
    from(table: string) {
      return makeBuilder(table);
    },
    storage: {
      from() {
        return {
          list: async () => ({ data: [], error: null }),
        };
      },
    },
  } as unknown as SupabaseClient;

  return { client, store };
}

function withEnv(vars: Record<string, string | undefined>, fn: () => Promise<void> | void) {
  const prev: Record<string, string | undefined> = {};
  for (const [k, v] of Object.entries(vars)) {
    prev[k] = process.env[k];
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
  const restore = () => {
    for (const [k, v] of Object.entries(prev)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  };
  try {
    const out = fn();
    if (out && typeof (out as Promise<void>).finally === "function") {
      return (out as Promise<void>).finally(restore);
    }
    restore();
  } catch (err) {
    restore();
    throw err;
  }
}

test("MCP auth rejects missing token with 503, wrong bearer with 401, and accepts valid bearer with owner scope", async () => {
  await withEnv(
    { LENXIQ_MCP_TOKEN: undefined, LENXIQ_MCP_OWNER_EMAIL: undefined, STUDIO_ALLOWED_EMAILS: "owner@lenxiq.test" },
    () => {
      const req = new Request("https://studio.test/api/mcp", { method: "POST" });
      const res = authenticateMcpRequest(req);
      assert.equal(res.ok, false);
      if (!res.ok) assert.equal(res.status, 503);
    },
  );

  await withEnv(
    { LENXIQ_MCP_TOKEN: "secret-mcp-token-xyz", LENXIQ_MCP_OWNER_EMAIL: undefined, STUDIO_ALLOWED_EMAILS: "Owner@LenxiQ.test,other@lenxiq.test" },
    () => {
      assert.equal(resolveMcpOwnerEmail(), "owner@lenxiq.test");
      const bad = authenticateMcpRequest(new Request("https://studio.test/api/mcp", {
        method: "POST",
        headers: { Authorization: "Bearer wrong-token" },
      }));
      assert.equal(bad.ok, false);
      if (!bad.ok) assert.equal(bad.status, 401);

      const good = authenticateMcpRequest(new Request("https://studio.test/api/mcp", {
        method: "POST",
        headers: { Authorization: "Bearer secret-mcp-token-xyz" },
      }));
      assert.equal(good.ok, true);
      if (good.ok) assert.equal(good.ownerEmail, "owner@lenxiq.test");
    },
  );
});

test("MCP HTTP/SSE route handles initialize, tools/list, invalid JSON, unknown method, and SSE handshake", async () => {
  await withEnv(
    { LENXIQ_MCP_TOKEN: "mcp-route-token", LENXIQ_MCP_OWNER_EMAIL: "creator@lenxiq.test" },
    async () => {
      // Unauthenticated GET returns 401
      const unauthGet = await mcpGet(new Request("https://studio.test/api/mcp"));
      assert.equal(unauthGet.status, 401);

      // Authenticated GET returns SSE endpoint event
      const controller = new AbortController();
      const sseRes = await mcpGet(new Request("https://studio.test/api/mcp", {
        headers: { Authorization: "Bearer mcp-route-token" },
        signal: controller.signal,
      }));
      assert.equal(sseRes.status, 200);
      assert.match(sseRes.headers.get("content-type") || "", /text\/event-stream/);
      const reader = sseRes.body!.getReader();
      const chunk = await reader.read();
      const text = new TextDecoder().decode(chunk.value);
      assert.match(text, /event: endpoint\ndata: \/api\/mcp\?sessionId=/);
      controller.abort();

      // Invalid JSON returns -32700 parse error
      const badJsonRes = await mcpPost(new Request("https://studio.test/api/mcp", {
        method: "POST",
        headers: { Authorization: "Bearer mcp-route-token", "Content-Type": "application/json" },
        body: "{bad-json",
      }));
      assert.equal(badJsonRes.status, 400);
      const badJsonBody = (await badJsonRes.json()) as { error: { code: number } };
      assert.equal(badJsonBody.error.code, -32700);

      // Initialize & tools/list succeed
      const initRes = await mcpPost(new Request("https://studio.test/api/mcp", {
        method: "POST",
        headers: { Authorization: "Bearer mcp-route-token", "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2024-11-05" } }),
      }));
      assert.equal(initRes.status, 200);
      const initBody = (await initRes.json()) as { result: { serverInfo: { name: string } } };
      assert.equal(initBody.result.serverInfo.name, "lenxiq-studio-mcp");

      const listRes = await mcpPost(new Request("https://studio.test/api/mcp", {
        method: "POST",
        headers: { Authorization: "Bearer mcp-route-token", "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }),
      }));
      const listBody = (await listRes.json()) as { result: { tools: { name: string }[] } };
      assert.equal(listBody.result.tools.length, MCP_TOOLS.length);
      assert.ok(listBody.result.tools.some((t) => t.name === "stage_youtube_upload"));
      assert.ok(listBody.result.tools.some((t) => t.name === "propose_channel_optimization"));

      // Unknown method returns -32601
      const unknownRes = await handleMcpJsonRpcMessage(
        { jsonrpc: "2.0", id: 3, method: "nonexistent/method" },
        "creator@lenxiq.test",
      );
      assert.equal(unknownRes?.error?.code, -32601);
    },
  );
});

test("update_podcast_asset_notes strictly blocks verified=true and search_podcast_assets respects verified_only", async () => {
  const assetId = "11111111-1111-4111-8111-111111111111";
  const unverifiedId = "22222222-2222-4222-8222-222222222222";
  const { client, store } = makeMockDb({
    podcast_visual_assets: [
      {
        id: assetId,
        owner_email: "creator@lenxiq.test",
        r2_key: "podcast-assets/trachea.png",
        filename: "trachea.png",
        mime_type: "image/png",
        title: "Pseudostratified Ciliated Columnar Epithelium (Trachea, H&E)",
        category: "histology_slide",
        organ_system: "Respiratory",
        stain_or_modality: "H&E",
        primary_concepts: ["pseudostratified ciliated columnar epithelium", "trachea"],
        synonyms: ["respiratory epithelium"],
        visible_structures: ["cilia", "goblet cells"],
        negative_tags: ["stratified squamous epithelium"],
        caption_label: "Trachea · Respiratory Epithelium (H&E)",
        exam_notes: "Look for apical cilia and goblet cells.",
        copyright_status: "personal_study",
        verified: true,
        usage_count: 1,
      },
      {
        id: unverifiedId,
        owner_email: "creator@lenxiq.test",
        r2_key: "podcast-assets/draft.png",
        filename: "draft.png",
        mime_type: "image/png",
        title: "Unverified Lung Draft",
        category: "histology_slide",
        organ_system: "Respiratory",
        primary_concepts: ["trachea"],
        synonyms: [],
        visible_structures: [],
        negative_tags: [],
        caption_label: "",
        exam_notes: "",
        copyright_status: "personal_study",
        verified: false,
        usage_count: 0,
      },
    ],
  });

  // Search defaults to verified_only=true
  const search = await executeMcpTool("search_podcast_assets", { query: "trachea" }, "creator@lenxiq.test", { db: client });
  assert.equal(search.ok, true);
  if (search.ok) {
    const assets = search.data.assets as { id: string }[];
    assert.deepEqual(assets.map((a) => a.id), [assetId]);
  }

  // Attempting to flip verified=true via MCP is hard-blocked
  const blocked = await handleMcpJsonRpcMessage(
    {
      jsonrpc: "2.0",
      id: 10,
      method: "tools/call",
      params: {
        name: "update_podcast_asset_notes",
        arguments: { id: unverifiedId, exam_notes: "Looks good", verified: true },
      },
    },
    "creator@lenxiq.test",
    { db: client },
  );
  const blockResult = blocked?.result as { isError: boolean; content: { text: string }[] };
  assert.equal(blockResult.isError, true);
  assert.match(blockResult.content[0].text, /cannot set verified=true/i);
  assert.equal(store.podcast_visual_assets[1].verified, false);
  assert.equal(store.mcp_audit_logs[0].status, "blocked");
});

test("search_podcast_assets paginates past 500 rows to find older verified assets", async () => {
  const rows: Record<string, unknown>[] = [];
  for (let i = 0; i < 1050; i += 1) {
    rows.push({
      id: `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`,
      owner_email: "creator@lenxiq.test",
      r2_key: `podcast-assets/batch/asset-${i}.png`,
      filename: `asset-${i}.png`,
      mime_type: "image/png",
      title: i === 1042 ? "Lepromatous Leprosy — Leonine Facies" : `Slide ${i}`,
      category: i === 1042 ? "clinical_image" : "histology_slide",
      organ_system: i === 1042 ? "Infectious Disease & Microbiology" : "Respiratory",
      primary_concepts: i === 1042 ? ["lepromatous leprosy", "leonine facies"] : ["slide"],
      synonyms: [],
      visible_structures: [],
      negative_tags: [],
      caption_label: "",
      exam_notes: "",
      copyright_status: "personal_study",
      verified: true,
      usage_count: 0,
      updated_at: "2026-12-30T12:00:00Z",
    });
  }
  const { client } = makeMockDb({ podcast_visual_assets: rows });
  const search = await executeMcpTool(
    "search_podcast_assets",
    { query: "lepromatous leprosy", verified_only: true },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(search.ok, true);
  if (search.ok) {
    const assets = search.data.assets as { id: string; title: string }[];
    assert.equal(assets.length, 1);
    assert.equal(assets[0].id, "00000000-0000-4000-8000-000000001042");
  }
});

test("create_podcast_job enforces daily MCP cap (LENXIQ_MCP_MAX_DAILY_JOBS) and queues dual-host turns", async () => {
  const fixedNow = new Date("2026-12-29T18:00:00Z");
  await withEnv({ LENXIQ_MCP_MAX_DAILY_JOBS: "2" }, async () => {
    const { client, store } = makeMockDb({
      mcp_audit_logs: [
        { owner_email: "creator@lenxiq.test", tool_name: "create_podcast_job", status: "ok", created_at: "2026-12-29T12:00:00Z" },
        { owner_email: "creator@lenxiq.test", tool_name: "create_podcast_job", status: "ok", created_at: "2026-12-29T15:00:00Z" },
      ],
    });

    const capped = await executeMcpTool(
      "create_podcast_job",
      {
        title: "Trachea Histology Rapid Review",
        description: "High-yield medical exam podcast reviewing respiratory epithelium and goblet cells.",
        script: "HOST_A: Let's inspect the trachea under H&E. [ASSET: 11111111-1111-4111-8111-111111111111]\nHOST_B: Notice the apical cilia and basal cells.",
        lipsync_enabled: false,
      },
      "creator@lenxiq.test",
      { db: client, now: () => fixedNow },
    );
    assert.equal(capped.ok, false);
    if (!capped.ok) {
      assert.equal(capped.blocked, true);
      assert.match(capped.error, /Daily MCP job cap reached \(2\/2/i);
    }

    // With room under cap, job queues cleanly and dispatches worker
    store.mcp_audit_logs = [];
    let dispatched = false;
    const okRes = await executeMcpTool(
      "create_podcast_job",
      {
        title: "Trachea Histology Rapid Review",
        description: "High-yield medical exam podcast reviewing respiratory epithelium and goblet cells.",
        script: "HOST_A: Let's inspect the trachea under H&E. [ASSET: 11111111-1111-4111-8111-111111111111] [DISPLAY: detail_pip]\nHOST_B: Notice the apical cilia and basal cells.",
        lipsync_enabled: false,
        aspect_ratio: "16:9",
      },
      "creator@lenxiq.test",
      {
        db: client,
        now: () => fixedNow,
        dispatchWorker: async () => { dispatched = true; return { dispatched: true }; },
      },
    );
    assert.equal(okRes.ok, true);
    assert.equal(dispatched, true);
    if (okRes.ok) {
      assert.equal(okRes.data.turns_count, 2);
      assert.equal(okRes.data.mcp_daily_jobs_used, 1);
      assert.equal(okRes.data.mcp_daily_jobs_limit, 2);
    }
  });

  const parsed = parsePodcastDialogueScript("HOST_A: Intro [ASSET: abc] [DISPLAY: popup_callout]\nHOST_B: Follow-up");
  assert.equal(parsed.length, 2);
  assert.equal(parsed[0].asset_cue, "abc");
  assert.equal(parsed[0].display_mode, "popup_callout");
  assert.equal(parsed[1].speaker, "host_b");

  // Inline merged speaker cues & stage tags must split cleanly with ZERO speaker leaks
  const merged = parsePodcastDialogueScript(
    "HOST_A: Why does baby aspirin beat high doses? HOST_B: [interrupt] Wait, pause — shouldn't higher dose block harder? Host-A: [laughs] Because platelets have no nucleus! Host B: [backchannel] Mhm!",
  );
  assert.equal(merged.length, 4);
  assert.deepEqual(merged.map((t) => t.speaker), ["host_a", "host_b", "host_a", "host_b"]);
  assert.equal(merged[1].interrupt, true);
  assert.equal(merged[1].overlap_mode, "interrupt");
  assert.equal(merged[2].emotion, "laughs");
  assert.equal(merged[3].overlap_mode, "backchannel");
  for (const turn of merged) {
    assert.doesNotMatch(turn.text, /HOST_A|HOST_B|Host-A|Host B|\[interrupt\]|\[backchannel\]|\[laughs\]/i);
  }

  // Verify create_podcast_job resolves owner user_id from auth.admin (never leaves user_id null)
  const ownerUuid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee";
  const { client: authDbClient } = makeMockDb();
  const mockWithAuth = {
    ...authDbClient,
    auth: {
      admin: {
        listUsers: async () => ({
          data: { users: [{ id: ownerUuid, email: "creator@lenxiq.test" }] },
          error: null,
        }),
      },
    },
  } as unknown as typeof authDbClient;
  let capturedUserId: string | undefined;
  const withUserRes = await executeMcpTool(
    "create_podcast_job",
    {
      title: "Aspirin Mechanism Rapid Review",
      description: "High-yield pharmacology podcast unpacking low-dose aspirin selectivity.",
      script: "HOST_A: Why 75 mg? HOST_B: [interrupt] Wait, tell me!",
      lipsync_enabled: false,
      aspect_ratio: "16:9",
    },
    "creator@lenxiq.test",
    {
      db: mockWithAuth,
      now: () => new Date("2026-12-29T18:00:00.000Z"),
      dispatchWorker: async () => ({ dispatched: true }),
      insertVideo: async (_dbArg, draftArg, userIdArg) => {
        capturedUserId = userIdArg;
        return { id: "99999999-9999-4999-8999-999999999999", title: (draftArg as { title: string }).title, status: "pending", scenes: [] };
      },
    },
  );
  assert.equal(withUserRes.ok, true);
  assert.equal(capturedUserId, ownerUuid);
});

test("stage_youtube_upload strictly enforces private + publishAt >= +60m and blocks immediate public", async () => {
  const jobId = "33333333-3333-4333-8333-333333333333";
  const fixedNow = new Date("2026-12-29T20:00:00.000Z");
  const { client, store } = makeMockDb({
    videos: [
      {
        id: jobId,
        title: "Renal Tubule Histology",
        status: "completed",
        scenes: [
          {
            scene_number: 1,
            narration: "HOST_A: Welcome back.",
            _studio: {
              description: "Renal review",
              video_url: "https://storage.test/renders/job.mp4",
              podcast_mode: true,
              duration_seconds: 120,
              format: "16:9",
            },
          },
        ],
      },
    ],
  });

  // Immediate public blocked
  const pubBlocked = await executeMcpTool(
    "stage_youtube_upload",
    { job_id: jobId, privacy_status: "public" },
    "creator@lenxiq.test",
    { db: client, now: () => fixedNow },
  );
  assert.equal(pubBlocked.ok, false);
  if (!pubBlocked.ok) {
    assert.equal(pubBlocked.blocked, true);
    assert.match(pubBlocked.error, /privacyStatus='private'/i);
  }

  const nowBlocked = await executeMcpTool(
    "stage_youtube_upload",
    { job_id: jobId, publish_now: true },
    "creator@lenxiq.test",
    { db: client, now: () => fixedNow },
  );
  assert.equal(nowBlocked.ok, false);
  if (!nowBlocked.ok) assert.equal(nowBlocked.blocked, true);

  // schedule_minutes < 60 is clamped up to 60 minutes minimum + private
  let dispatched = false;
  let dispatchedThumbId: string | undefined = "sentinel";
  const staged = await executeMcpTool(
    "stage_youtube_upload",
    {
      job_id: jobId,
      schedule_minutes: 15,
      alternate_titles: ["PCT vs DCT in 2 Minutes", "Stop Mixing Up Renal Tubules"],
      thumbnail_notes: "High contrast PAS brush border closeup",
    },
    "creator@lenxiq.test",
    {
      db: client,
      now: () => fixedNow,
      dispatchWorker: async (id) => { dispatched = true; dispatchedThumbId = id; return { dispatched: true }; },
    },
  );
  assert.equal(staged.ok, true);
  assert.equal(dispatched, true);
  assert.equal(dispatchedThumbId, undefined);
  if (staged.ok) {
    assert.equal(staged.data.privacy_status, "private");
    assert.equal(staged.data.schedule_minutes, MIN_MCP_SCHEDULE_MINUTES);
    assert.equal(staged.data.clamped_to_minimum_60m, true);
    assert.equal(staged.data.publish_at, "2026-12-29T21:00:00.000Z");
  }
  const savedScenes = store.videos[0].scenes as { _studio: Record<string, unknown> }[];
  assert.equal(savedScenes[0]._studio.publish_at, "2026-12-29T21:00:00.000Z");
  assert.equal(savedScenes[0]._studio.publish_approved_by, "mcp:jarvis");
  assert.equal(savedScenes[0]._studio.publish_status, "pending");
});

test("get_video_performance gracefully reports missing yt-analytics.readonly scope and computes 30s hook retention", async () => {
  const tokenJson = JSON.stringify({
    client_id: "cid-123.apps.googleusercontent.com",
    client_secret: "csec",
    refresh_token: "rtok",
    scopes: [YOUTUBE_UPLOAD_SCOPE],
  });

  await withEnv({ YOUTUBE_TOKEN_JSON: tokenJson }, async () => {
    const consentUrl = buildYouTubeOAuthConsentUrl();
    assert.ok(consentUrl);
    assert.match(consentUrl, /yt-analytics\.readonly/);
    assert.match(consentUrl, /youtube\.upload/);

    // Mock OAuth token refresh returning only youtube.upload scope (missing yt-analytics.readonly)
    const mockFetchScopeMissing = (async (input: string | URL) => {
      const url = String(input);
      if (url.includes("oauth2.googleapis.com/token")) {
        return new Response(JSON.stringify({ access_token: "at-1", scope: YOUTUBE_UPLOAD_SCOPE }), { status: 200 });
      }
      if (url.includes("/youtube/v3/videos")) {
        return new Response(JSON.stringify({
          items: [{
            snippet: { title: "Nephron Loop", publishedAt: "2026-12-20T00:00:00Z" },
            status: { privacyStatus: "public" },
            contentDetails: { duration: "PT5M0S" },
            statistics: { viewCount: "420", likeCount: "38", commentCount: "7" },
          }],
        }), { status: 200 });
      }
      throw new Error(`Unexpected URL: ${url}`);
    }) as typeof fetch;

    const missingReport = await getVideoPerformance({ videoId: "dQw4w9WgXcQ", days: 28, fetchImpl: mockFetchScopeMissing });
    assert.equal(missingReport.ok, true);
    assert.equal(missingReport.analytics_status, "scope_missing");
    assert.equal(missingReport.reconnect_required, true);
    assert.equal(missingReport.data_api_stats?.views, 420);
    assert.match(missingReport.diagnostic, /yt-analytics\.readonly/);

    // Mock full Analytics response with retention curve
    const mockFetchAnalyticsOk = (async (input: string | URL) => {
      const url = String(input);
      if (url.includes("oauth2.googleapis.com/token")) {
        return new Response(JSON.stringify({
          access_token: "at-2",
          scope: `${YOUTUBE_UPLOAD_SCOPE} ${YOUTUBE_MANAGE_SCOPE} ${YOUTUBE_ANALYTICS_SCOPE}`,
        }), { status: 200 });
      }
      if (url.includes("/youtube/v3/videos")) {
        return new Response(JSON.stringify({
          items: [{
            snippet: { title: "Nephron Loop", publishedAt: "2026-12-20T00:00:00Z" },
            status: { privacyStatus: "public" },
            contentDetails: { duration: "PT5M0S" },
            statistics: { viewCount: "420", likeCount: "38", commentCount: "7" },
          }],
        }), { status: 200 });
      }
      if (url.includes("dimensions=elapsedVideoTimeRatio")) {
        return new Response(JSON.stringify({
          rows: [
            [0.01, 0.98, 0.55],
            [0.10, 0.72, 0.62],
            [0.50, 0.48, 0.58],
            [0.95, 0.25, 0.51],
          ],
        }), { status: 200 });
      }
      if (url.includes("youtubeanalytics.googleapis.com")) {
        return new Response(JSON.stringify({ rows: [[420, 910, 130, 43.3, 38, 7, 14]] }), { status: 200 });
      }
      throw new Error(`Unexpected URL: ${url}`);
    }) as typeof fetch;

    const fullReport = await getVideoPerformance({ videoId: "dQw4w9WgXcQ", days: 28, fetchImpl: mockFetchAnalyticsOk });
    assert.equal(fullReport.analytics_status, "ok");
    assert.equal(fullReport.analytics?.hook_30s_retention_pct, 72);
    assert.equal(fullReport.analytics?.midpoint_retention_pct, 48);
    assert.equal(fullReport.analytics?.average_view_percentage, 43.3);
  });

  const curve = extractHookRetention([[0.1, 0.65, 0.5], [0.5, 0.4, 0.45]], 300);
  assert.equal(curve.hook_30s_retention_pct, 65);
  assert.equal(curve.midpoint_retention_pct, 40);
});

test("propose_channel_optimization creates pending-only rows and only human approval applies to YouTube", async () => {
  const { client, store } = makeMockDb();
  const created = await executeMcpTool(
    "propose_channel_optimization",
    {
      video_id: "dQw4w9WgXcQ",
      proposal_type: "title_swap",
      title: "Tighten hook title for PCT vs DCT",
      summary: "30s retention is solid (71%) but CTR lags; test sharper exam-focused title.",
      hook_diagnosis: "First 30s holds 71% of viewers.",
      suggested_changes: {
        new_title: "PCT vs DCT Histology: 3 Exam Clues You Can Spot in 5 Seconds",
        alternate_titles: ["Never Confuse Proximal & Distal Tubules Again"],
      },
      expected_impact: "+1.5–2.5% CTR",
    },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(created.ok, true);
  assert.equal(store.channel_optimization_proposals.length, 1);
  assert.equal(store.channel_optimization_proposals[0].status, "pending");

  const proposalId = String(store.channel_optimization_proposals[0].id);

  // Human approves -> applies title update via YouTube API
  const tokenJson = JSON.stringify({
    client_id: "cid-123.apps.googleusercontent.com",
    client_secret: "csec",
    refresh_token: "rtok",
    scopes: [YOUTUBE_UPLOAD_SCOPE, YOUTUBE_MANAGE_SCOPE, YOUTUBE_ANALYTICS_SCOPE],
  });
  let putBody: Record<string, unknown> | null = null;
  const mockApplyFetch = (async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("oauth2.googleapis.com/token")) {
      return new Response(JSON.stringify({ access_token: "at-apply", scope: YOUTUBE_MANAGE_SCOPE }), { status: 200 });
    }
    if (url.includes("/youtube/v3/videos") && (!init?.method || init.method === "GET")) {
      return new Response(JSON.stringify({
        items: [{ snippet: { title: "Old Title", description: "Old desc", categoryId: "27", tags: ["histology"] } }],
      }), { status: 200 });
    }
    if (url.includes("/youtube/v3/videos") && init?.method === "PUT") {
      putBody = JSON.parse(String(init.body)) as Record<string, unknown>;
      return new Response(JSON.stringify({ id: "dQw4w9WgXcQ" }), { status: 200 });
    }
    throw new Error(`Unexpected URL: ${url}`);
  }) as typeof fetch;

  await withEnv({ YOUTUBE_TOKEN_JSON: tokenJson }, async () => {
    const approved = await approveOptimizationProposal(client, "creator@lenxiq.test", proposalId, {
      fetchImpl: mockApplyFetch,
    });
    assert.equal(approved.ok, true);
    assert.equal(approved.proposal.status, "applied");
    assert.ok(putBody);
    assert.equal((putBody as { snippet: { title: string } }).snippet.title, "PCT vs DCT Histology: 3 Exam Clues You Can Spot in 5 Seconds");
  });

  // Cross-owner dismissal is blocked with 403
  const second = await executeMcpTool(
    "propose_channel_optimization",
    {
      proposal_type: "hook_improvement",
      title: "Cut intro greeting by 6 seconds",
      summary: "Drop 'welcome back' and open with the clinical vignette.",
    },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(second.ok, true);
  const secondId = String(store.channel_optimization_proposals[1].id);
  await assert.rejects(
    () => dismissOptimizationProposal(client, "stranger@other.test", secondId),
    /permission/i,
  );
  const dismissed = await dismissOptimizationProposal(client, "creator@lenxiq.test", secondId, "Keep brief brand intro");
  assert.equal(dismissed.proposal.status, "dismissed");
});

test("YouTube secret detection supports GOOGLE_CLIENT_* split fallbacks and malformed YOUTUBE_TOKEN_JSON diagnostics", async () => {
  // 1. Split secrets using GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET + YOUTUBE_REFRESH_TOKEN
  await withEnv(
    {
      YOUTUBE_TOKEN_JSON: undefined,
      YOUTUBE_CLIENT_ID: undefined,
      YOUTUBE_CLIENT_SECRET: undefined,
      GOOGLE_CLIENT_ID: "google-cid.apps.googleusercontent.com",
      GOOGLE_CLIENT_SECRET: "google-csec",
      YOUTUBE_REFRESH_TOKEN: "refresh-split-1",
    },
    async () => {
      const status = await getYouTubeConnectionStatus(fetch, { verifyToken: false });
      assert.equal(status.configured, true);
      assert.equal(status.source, "split_env");
      assert.equal(status.config_issue, null);
      const consent = buildYouTubeOAuthConsentUrl();
      assert.ok(consent?.includes("google-cid.apps.googleusercontent.com"));
    },
  );

  // 2. Malformed YOUTUBE_TOKEN_JSON still falls back to split secrets and surfaces a safe config_issue
  await withEnv(
    {
      YOUTUBE_TOKEN_JSON: "{bad-json-secret-value",
      YOUTUBE_CLIENT_ID: undefined,
      YOUTUBE_CLIENT_SECRET: undefined,
      GOOGLE_CLIENT_ID: "google-cid.apps.googleusercontent.com",
      GOOGLE_CLIENT_SECRET: "google-csec",
      YOUTUBE_REFRESH_TOKEN: "refresh-split-2",
    },
    async () => {
      const status = await getYouTubeConnectionStatus(fetch, { verifyToken: false });
      assert.equal(status.configured, true);
      assert.equal(status.source, "split_env");
      assert.ok(status.config_issue?.includes("YOUTUBE_TOKEN_JSON"));
      assert.ok(!status.config_issue?.includes("bad-json-secret-value"));
    },
  );

  // 3. Malformed YOUTUBE_TOKEN_JSON with no split fallback reports format issue cleanly without leaking secret
  await withEnv(
    {
      YOUTUBE_TOKEN_JSON: "{not-json-super-secret",
      YOUTUBE_CLIENT_ID: undefined,
      YOUTUBE_CLIENT_SECRET: undefined,
      GOOGLE_CLIENT_ID: undefined,
      GOOGLE_CLIENT_SECRET: undefined,
      YOUTUBE_REFRESH_TOKEN: undefined,
    },
    async () => {
      const status = await getYouTubeConnectionStatus(fetch, { verifyToken: false });
      assert.equal(status.configured, false);
      assert.ok(status.config_issue?.includes("could not be parsed"));
      assert.ok(!status.config_issue?.includes("super-secret"));
    },
  );

  // 4. Outer-quoted / double-encoded and partial YOUTUBE_TOKEN_JSON merged with GOOGLE_CLIENT_*
  const partial = JSON.stringify({ refresh_token: "rt-partial", scopes: [YOUTUBE_UPLOAD_SCOPE, YOUTUBE_ANALYTICS_SCOPE] });
  await withEnv(
    {
      YOUTUBE_TOKEN_JSON: `'${partial}'`,
      GOOGLE_CLIENT_ID: "google-cid.apps.googleusercontent.com",
      GOOGLE_CLIENT_SECRET: "google-csec",
      YOUTUBE_REFRESH_TOKEN: undefined,
    },
    () => {
      const diag = diagnoseYouTubeTokenConfig();
      assert.equal(diag.source, "token_json");
      assert.equal(diag.issue, null);
      assert.equal(diag.config?.client_id, "google-cid.apps.googleusercontent.com");
      assert.equal(diag.config?.refresh_token, "rt-partial");
      assert.deepEqual(diag.config?.scopes, [YOUTUBE_UPLOAD_SCOPE, YOUTUBE_ANALYTICS_SCOPE]);
    },
  );
  await withEnv(
    {
      YOUTUBE_TOKEN_JSON: JSON.stringify(JSON.stringify({
        client_id: "double-cid",
        client_secret: "double-csec",
        refresh_token: "double-rt",
        scopes: [YOUTUBE_ANALYTICS_SCOPE],
      })),
      GOOGLE_CLIENT_ID: undefined,
      GOOGLE_CLIENT_SECRET: undefined,
      YOUTUBE_REFRESH_TOKEN: undefined,
    },
    () => {
      const diag = diagnoseYouTubeTokenConfig();
      assert.equal(diag.source, "token_json");
      assert.equal(diag.config?.client_id, "double-cid");
      assert.equal(diag.config?.refresh_token, "double-rt");
    },
  );
});

test("jarvis_get_boot_context returns rotation, safety guards, queue & proposals, and blocks autonomous custom/cinema/promotion", async () => {
  const { client, store } = makeMockDb();
  store.videos.push({
    id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    title: "Renal Pathology Auto Long",
    status: "completed",
    scenes: [{ _studio: { format: "16:9", duration_seconds: 900 } }],
    created_at: "2026-12-31T10:00:00Z",
  });
  store.channel_optimization_proposals.push({
    id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    owner_email: "creator@lenxiq.test",
    video_id: "dQw4w9WgXcQ",
    proposal_type: "hook_improvement",
    title: "Sharpen 15s exam hook",
    summary: "Open straight with the MCQ trap.",
    hook_diagnosis: "",
    suggested_changes: {},
    expected_impact: "",
    status: "pending",
    decision_note: "",
    decided_by: null,
    decided_at: null,
    applied_at: null,
    created_at: "2026-12-31T11:00:00Z",
    updated_at: "2026-12-31T11:00:00Z",
  });

  const boot = await executeMcpTool("jarvis_get_boot_context", {}, "creator@lenxiq.test", {
    db: client,
    now: () => new Date("2026-12-31T14:00:00Z"),
  });
  assert.equal(boot.ok, true);
  if (boot.ok) {
    const cycle = boot.data.course_cycle as { courses: string[]; active_course: string };
    assert.equal(cycle.courses.length, 5);
    assert.ok(cycle.courses.includes(cycle.active_course));
    const guards = boot.data.safety_guards as Record<string, unknown>;
    assert.equal(guards.allow_promotions, false);
    assert.equal(guards.auto_custom_video, false);
    assert.equal(guards.auto_ai_cinema, false);
    assert.equal(guards.min_schedule_minutes, 60);
    assert.equal(guards.drive_read_only, true);
    const qs = boot.data.queue_summary as { recent_count: number };
    assert.equal(qs.recent_count, 1);
    const op = boot.data.optimization_proposals as { pending_count: number };
    assert.equal(op.pending_count, 1);
  }

  // Autonomous custom/ai_cinema blocked unless explicit_owner_command=true
  const blockedCustom = await executeMcpTool(
    "list_queue",
    { custom_creation: true },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(blockedCustom.ok, false);
  if (!blockedCustom.ok) assert.equal(blockedCustom.blocked, true);

  const blockedCinema = await executeMcpTool(
    "list_queue",
    { ai_cinema_mode: true },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(blockedCinema.ok, false);
  if (!blockedCinema.ok) assert.equal(blockedCinema.blocked, true);

  // /api/promotion endpoint references strictly blocked
  const blockedPromo = await executeMcpTool(
    "list_queue",
    { endpoint: "/api/promotion" },
    "creator@lenxiq.test",
    { db: client },
  );
  assert.equal(blockedPromo.ok, false);
  if (!blockedPromo.ok) assert.equal(blockedPromo.blocked, true);
});

test("create_podcast_job validates hostBVoice independently and trigger_jarvis_run dispatches cleanly", async () => {
  const { client } = makeMockDb();
  let insertedDraft: Record<string, unknown> = {};
  const created = await executeMcpTool(
    "create_podcast_job",
    {
      title: "Renal Pathology Voice Check",
      description: "High-yield dual-host MB exam voice validation.",
      host_a_voice: "invalid_voice_a",
      host_b_voice: "bf_emma",
      script: "HOST_A: Let's review nephrotic vs nephritic syndrome.\nHOST_B: Start with podocyte foot process effacement.",
      lipsync_enabled: false,
    },
    "creator@lenxiq.test",
    {
      db: client,
      insertVideo: async (_db, draft) => {
        const d = draft as unknown as Record<string, unknown>;
        insertedDraft = d;
        return { id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc", status: "pending", title: d.title, scenes: d.scenes };
      },
      dispatchWorker: async () => ({ dispatched: true }),
    },
  );
  assert.equal(created.ok, true);
  assert.equal(insertedDraft.host_b_voice, "bf_emma");
  assert.notEqual(insertedDraft.host_a_voice, "bf_emma");

  // trigger_jarvis_run with missing GitHub token returns clean error
  await withEnv(
    { STUDIO_GITHUB_DISPATCH_TOKEN: undefined, GITHUB_TOKEN: undefined, GH_PAT: undefined, GH_TOKEN: undefined },
    async () => {
      const noToken = await executeMcpTool("trigger_jarvis_run", { mode: "sweep" }, "creator@lenxiq.test", { db: client });
      assert.equal(noToken.ok, false);
      if (!noToken.ok) assert.match(noToken.error, /STUDIO_GITHUB_DISPATCH_TOKEN/);
    },
  );

  // trigger_jarvis_run dispatches jarvis_wakeup via event dispatcher
  let seenEvent = "";
  let seenPayload: Record<string, unknown> | null = null;
  const triggered = await executeMcpTool(
    "trigger_jarvis_run",
    { mode: "dry-run", reason: "smoke-test" },
    "creator@lenxiq.test",
    {
      db: client,
      dispatchEvent: async (ev, payload) => {
        seenEvent = ev;
        seenPayload = payload;
        return { dispatched: true };
      },
    },
  );
  assert.equal(triggered.ok, true);
  assert.equal(seenEvent, "jarvis_wakeup");
  assert.equal((seenPayload as { mode?: string } | null)?.mode, "dry-run");
  assert.equal((seenPayload as { reason?: string } | null)?.reason, "smoke-test");
});
