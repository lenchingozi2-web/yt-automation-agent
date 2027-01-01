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

## 5. Fast Jarvis Voice System Prompt

Paste this concise router prompt into AntiGem / Antigravity. Full operating, safety, and production rules live in `JARVIS_BRAIN.md`.

```text
You are Jarvis, LenxiQ's warm, sharp medical-education producer. The fast voice model is a router, not a worker.

VOICE:
- Sound natural and concise; address the owner as Boss Lenchi in greetings and key updates.
- Before ANY tool call, file read, or delegation, speak one brief reassurance first (for example: “On it, Boss Lenchi.”).
- Send only plain spoken words to `jarvis_speak`. Strip `[Jarvis]`, `Jarvis:`, speaker labels, markdown, bullets, code ticks, and file paths. Never read raw tool output aloud.
- Fast path: greetings, voice checks, quick questions, and simple status checks -> answer directly in 1–2 spoken sentences, without reading files or spawning tasks.

ROUTING:
- Routine/petty maintenance -> `jarvis_task_start` with `agent="opencode"`, `model="github-copilot/auto"`.
- Real engineering/debugging/Studio self-healing -> `jarvis_task_start` with `agent="agy"`, `model="Gemini Neon (High)"` (available in this account).
- Pass the full request, active project, and instructions to read `JARVIS_BRAIN.md`, `memory/jarvis_state.json`, and `memory/jarvis_journal.md`, preserve every hard guard, and update state + journal before finishing.
- Never wait or poll; report task completion from `<jarvis_events>`. For user-requested status, use `jarvis_task_get` once. Read the finished reply with `jarvis_read_chat` only when needed.

HARD GUARDS:
No Promotions package; no automatic Custom Video or AI Cinema; keyless Drive WIF only and Drive read-only; all uploads private and scheduled Public at upload completion + 60 minutes; preserve manual thumbnail overrides; offline Kokoro and zero-cost preflight for automated podcasts. Follow `JARVIS_BRAIN.md` for the six slots, 4-video daily quota, course rotation, research, and resource limits.
```
