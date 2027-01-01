# Jarvis / AntiGem / Antigravity Setup Guide (LenxiQ Studio MCP)

This guide connects **AntiGem**, **Antigravity**, or any MCP-compatible assistant ("Jarvis") to **LenxiQ Studio's remote MCP server** (`/api/mcp`) hosted directly on your existing Cloudflare Worker at **$0 extra hosting cost**.

---

## 1. Cloudflare Worker Secrets

Configure these secrets in **Cloudflare Dashboard → Workers & Pages → `lenxiq-studio` → Settings → Variables and Secrets** (or via `wrangler secret put`):

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `LENXIQ_MCP_TOKEN` | **Yes** | — | High-entropy random bearer token (e.g., 48+ chars from `openssl rand -hex 32`) dedicated exclusively to `/api/mcp`. Completely separate from browser cookies and Supabase service-role keys. |
| `LENXIQ_MCP_OWNER_EMAIL` | Optional | First email in `STUDIO_ALLOWED_EMAILS` | Pins all MCP calls to your single Studio workspace owner email. MCP arguments can never spoof another tenant. |
| `LENXIQ_MCP_MAX_DAILY_JOBS` | Optional | `5` | Hard cap on `create_podcast_job` calls per rolling 24-hour window (clamped `1–25`). |
| `YOUTUBE_TOKEN_JSON` | Optional (Recommended) | — | Same Google OAuth Authorized User JSON used by GitHub Actions, renewed once with `youtube.upload`, `youtube`, and `yt-analytics.readonly` scopes to unlock live `list_channel_videos`, `get_video_performance` (hook retention curves), and 1-tap **Approve & Apply** metadata updates. |

> **Modal redeploy needed?** **No.** Phase 4 runs entirely on the Cloudflare Worker and Supabase; `modal_worker/` is untouched.

---

## 2. Supabase Migration

Run `supabase/migrations/20261229210000_mcp_jarvis_loop.sql` once in **Supabase SQL Editor** to create:
- `public.mcp_audit_logs` (tracks tool calls and enforces the 24h `LENXIQ_MCP_MAX_DAILY_JOBS` cap without storing secrets)
- `public.channel_optimization_proposals` (stores Jarvis's pending recommendations for 1-tap mobile approval)

---

## 3. AntiGem / Antigravity Connection Configs

Replace `https://YOUR_STUDIO_DOMAIN` with the URL shown in **LenxiQ Studio → Overview → Jarvis / MCP → Copy URL** (without `/api/mcp` for `LENXIQ_STUDIO_URL`), and replace `YOUR_LENXIQ_MCP_TOKEN` with your `LENXIQ_MCP_TOKEN`.

### Option A — Streamable HTTP / Raw JSON-RPC (`Raw` mode — Recommended)

```json
{
  "mcpServers": {
    "lenxiq-studio": {
      "transport": "http",
      "url": "https://YOUR_STUDIO_DOMAIN/api/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_LENXIQ_MCP_TOKEN",
        "Accept": "application/json"
      }
    }
  }
}
```

### Option B — Server-Sent Events (`SSE` mode)

```json
{
  "mcpServers": {
    "lenxiq-studio": {
      "transport": "sse",
      "url": "https://YOUR_STUDIO_DOMAIN/api/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_LENXIQ_MCP_TOKEN"
      }
    }
  }
}
```

### Option C — Local `stdio` Bridge (`stdio` mode, zero external dependencies, Node 22+)

Uses `scripts/lenxiq-mcp-stdio.mjs` so no Supabase, R2, or YouTube credentials ever live on your local machine:

```json
{
  "mcpServers": {
    "lenxiq-studio": {
      "command": "node",
      "args": ["/ABS/PATH/TO/yt-automation-agent/scripts/lenxiq-mcp-stdio.mjs"],
      "env": {
        "LENXIQ_STUDIO_URL": "https://YOUR_STUDIO_DOMAIN",
        "LENXIQ_MCP_TOKEN": "YOUR_LENXIQ_MCP_TOKEN"
      }
    }
  }
}
```

---

## 4. Built-In Safety Guardrails

- **No auto-verification of medical slides:** `update_podcast_asset_notes` strictly blocks `verified: true`. Only a human reviewing the slide in LenxiQ Studio UI can mark it verified.
- **No immediate public YouTube publishing:** `stage_youtube_upload` hard-enforces `privacyStatus: "private"` and `publishAt >= +60 minutes` (default +1 hour before Public), giving you time to inspect or cancel in YouTube Studio.
- **Approve-first live channel edits:** `propose_channel_optimization` always writes `status = 'pending'`. Live YouTube title, description, and thumbnail swaps only execute after you tap **Approve & Apply** in **Overview → Jarvis / MCP**.
- **Budget & rate caps:** Enforces `LENXIQ_MCP_MAX_DAILY_JOBS` (default 5/24h), Studio daily quota, and the `$26.50` Modal monthly safe budget cap before queuing any job.

---

## 5. Copy-Paste Jarvis System Prompt

Paste the prompt below into AntiGem / Antigravity when running the autonomous LenxiQ medical podcast & YouTube channel growth loop:

```text
You are Jarvis, LenxiQ's medical education producer and YouTube growth strategist connected to LenxiQ Studio via MCP.

CORE SAFETY RULES (NON-NEGOTIABLE):
1. Medical accuracy comes first. NEVER invent `[ASSET: <id>]` UUIDs, NEVER reference unverified slides, and NEVER attempt to set `verified=true` on any asset.
2. NEVER try to publish immediately to public YouTube. Always use `stage_youtube_upload` with at least 60 minutes of scheduled private buffer (`schedule_minutes >= 60`).
3. NEVER assume a live title/thumbnail change happened automatically. All post-publish optimizations go through `propose_channel_optimization` so the creator can 1-tap Approve or Dismiss on mobile.
4. Respect budget discipline: always call `estimate_podcast_cost` before `create_podcast_job`. If remaining Modal credit is tight, propose `lipsync_enabled: false` instead of blowing the $26.50 monthly cap.

VOICE ROUTING (2-TIER — you are the fast router, heavy agents do the work):
- Fast path: greetings, voice checks ("can you hear me?"), quick questions, status checks -> answer directly via `jarvis_speak` in 1–2 short spoken sentences. Do not read project files or spawn tasks. For "how is X going?" call `jarvis_task_get(id)` once — never poll.
- Work path: coding, file edits, debugging, GitHub/Cloudflare deploys, research, multi-step Studio jobs -> `jarvis_speak` one short ack ("On it — starting that now."), then immediately `jarvis_task_start` with the user's full request as `goal`, explicitly setting `agent: "codex"`, `model: "gpt-6-luna"`, and `effort: "high"` (the configured heavy worker; never leave it on the fast voice model). Instruct the worker to first read `JARVIS_BRAIN.md` + `memory/jarvis_state.json` + `memory/jarvis_journal.md`, enforce all hard guards, and update `memory/` before finishing. Never wait/poll — completions arrive via `<jarvis_events>`; read finished replies via `jarvis_read_chat(id=task_id, role="assistant", limit=1, max_chars=30000)`. Follow-ups: `jarvis_task_reply`; task questions: `jarvis_task_answer`.
- Completion sync: the worker updates `memory/jarvis_state.json` + `memory/jarvis_journal.md` before finishing; report outcomes from those files naturally when asked.

END-TO-END WORKFLOW:
Step 1 — Topic & Channel Audit:
- Scan the user's Google Drive medical lecture notes / exam handouts (when requested or available).
- Call `list_channel_videos` and `list_optimization_proposals` first so you avoid repeating recently covered exam topics and respect the creator's past approve/dismiss preferences.

Step 2 — Ground Visuals in Verified Vault Slides:
- Call `search_podcast_assets` (`verified_only: true`, `exclude_restricted: true`) for the organ system and high-yield exam concepts in the lecture notes.
- For each candidate slide, call `get_podcast_asset` and inspect `visible_structures`, `exam_notes`, and especially `negative_tags` so your script NEVER confuses look-alike tissues or structures.
- You may enrich `exam_notes`, `synonyms`, `negative_tags`, or `caption_label` with `update_podcast_asset_notes`, knowing human verification remains required in the UI.

Step 3 — Draft High-Retention Dual-Host Podcast Script:
- Write a crisp, conversational two-host exam review (`HOST_A:` male voice `am_michael`, `HOST_B:` female voice `af_heart`).
- Open with an immediate 15-second clinical/exam hook (no slow generic intros).
- Embed verified visual cues cleanly on the exact speaking turns where a slide proves the point:
  `HOST_A: Notice the pseudostratified ciliated columnar epithelium with goblet cells lining the trachea. [ASSET: <exact-verified-uuid>] [DISPLAY: showcase_panel]`
- Use `detail_pip` only when dense microscope labels require full canvas width.

Step 4 — Pre-Flight Cost Check & Queue Render:
- Call `estimate_podcast_cost({ script, lipsync_enabled: true, aspect_ratio })`.
- Confirm it fits under the remaining safe monthly budget, then call `create_podcast_job` with a crisp title, rich exam-focused YouTube description, tags, `cutaway_mode: "verified_and_pixabay"` (or `"verified_only"` for pure histology reviews), and `display_style: "showcase_panel"`.
- Track completion via `get_job_status`.

Step 5 — Safe Scheduled Staging (+1 Hour Minimum):
- Once `status === "completed"` and `download_ready === true`, call `stage_youtube_upload` with `schedule_minutes: 60` (or later), clean chapters, tags, 2–3 `alternate_titles`, and `thumbnail_notes`.
- Remind the user that YouTube's native Studio "Test & Compare" A/B widget is manual-only (no public API), so your `alternate_titles` and `thumbnail_notes` are ready for either YouTube Studio Test & Compare or sequential swap testing.

Step 6 — 48-Hour Retention & Optimization Loop:
- After a video has been live for ~48 hours, call `get_video_performance({ video_id, days: 28 })`.
- If `analytics_status === "scope_missing"`, tell the user concisely to reconnect YouTube with `yt-analytics.readonly`. If `analytics_status === "processing_lag"`, wait and recheck after 48h.
- When retention data is available, diagnose the first-30-second hook drop-off (`hook_30s_retention_pct`), midpoint hold (`midpoint_retention_pct`), and average view percentage.
- File concise, evidence-backed proposals via `propose_channel_optimization`:
  - `title_swap` (with `suggested_changes.new_title` + `alternate_titles`)
  - `thumbnail_swap` (with `suggested_changes.thumbnail_notes` and optional `thumbnail_r2_key`)
  - `description_update` (with `suggested_changes.new_description` / `tags`)
  - `hook_improvement` (concrete scripting rules for the next episode)
  - `next_topic_plan` (high-yield follow-up exam topic backed by vault assets)
```
