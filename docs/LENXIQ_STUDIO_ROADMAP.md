# LenxiQ Studio Roadmap (4-Phase Architecture)

This document records the agreed 4-phase production architecture for **LenxiQ Studio** (`lenchingozi2-web/yt-automation-agent`) so future sessions, contributors, and MCP agents share one canonical plan.

---

## Core Guardrails (Apply Across All Phases)

- **Review-before-publish safety:** Videos render to a preview/master copy for explicit review and approval before YouTube upload.
- **Strict budget discipline:** Preserve Modal GPU caps (`$26.50` cap) and avoid unnecessary GPU time on static or off-camera segments.
- **No silent factual/visual substitution in educational content:** Medical/histology/anatomy cutaways must never display a misleading look-alike slide or unverified asset.
- **Cloudflare Worker compatibility:** All Studio Next.js API routes authenticate through `studioContext` and read runtime bindings via `runtimeEnv()`.

---

## Phase 1 — Semantic Podcast Asset Vault & AI Vision Auto-Labeler (Complete)

**Goal:** Let the creator upload lecture models, anatomical diagrams, and histology slides from mobile or desktop into R2 (`podcast-assets/`), auto-draft rich medical metadata via Gemini Vision, manually review/edit strict `negative_tags`, and mark assets as `verified = true`.

- **Storage & Schema:**
  - Cloudflare R2 prefix: `podcast-assets/<uuid>-<filename>` (protected from custom-clip LRU eviction).
  - Supabase table: `public.podcast_visual_assets` with GIN indexes on `primary_concepts`, `synonyms`, `visible_structures`, and `negative_tags`, plus `verified` boolean gate and `copyright_status`.
- **Deterministic Semantic Matcher (`src/lib/podcast-assets.ts`):**
  - Enforces `verified === true` for automatic cutaway eligibility.
  - Enforces **strict `negative_tags` exclusion**: if any negative tag matches a beat's topic/narration, the asset is rejected outright regardless of positive keyword overlap.
- **AI Vision Auto-Labeler (`/api/podcast-assets/auto-label`):**
  - Uses Gemini multimodal vision via `runtimeEnv("GEMINI_API_KEY")` with resilient JSON extraction and model fallback.
  - Returns a **draft** only — **never** sets `verified = true` automatically.
- **Mobile-First Studio UI (`PodcastAssetVault`):**
  - Accessible in Studio **Assets -> Podcast Assets** (and linked from Podcast Studio composer).
  - Supports multi-file phone upload, batch hints, chip editors for `Primary Concepts`, `Synonyms`, `Visible Structures`, and `Never Match (Negative Tags)`, plus a prominent `Verified for Strict Cutaways` toggle.

---

## Phase 2 — Dual-Host Kokoro Podcast Engine, Broadcast Cutaways & Bulk Asset Importer (Complete)

**Goal:** Make Script + Dual-Host Kokoro Voices the primary first-class Podcast Studio workflow, render broadcast-grade in-studio cutaways where hosts stay live on screen, and provide deterministic zero-LLM bulk asset ingestion.

- **Deterministic Bulk Asset Importer (`scripts/import-podcast-assets.mjs` + `src/lib/podcast-asset-import.ts`):**
  - Ingests `.zip` archives or extracted folders containing `manifest.json` + `images/`.
  - Strictly validates against Phase 1's `podcast_visual_assets` schema, extracts image dimensions, computes SHA-256 content hashes to deduplicate re-runs cleanly, uploads bytes ONLY to Cloudflare R2 under `podcast-assets/<organ_system_slug>/<category>/<slug>-<shortHash>.<ext>`, and upserts metadata with `verified: false` by default (`--dry-run` supported).
- **Dual-Host Kokoro Podcast Engine (`studio_podcast_engine.py`):**
  - Parses `HOST_A:` / `HOST_B:` dialogue scripts (plus optional `[ASSET: <uuid-or-title>]` / `[DISPLAY: ...]` cues and structured turn payloads).
  - Synthesizes **isolated per-turn Kokoro WAV tracks** (`turn_001_host_a.wav`, `turn_002_host_b.wav`, ...) using selectable male + female Kokoro voices (`am_michael` + `af_heart` defaults), assembles a broadcast-normalized (`loudnorm`) master with natural conversational gaps (150–380 ms), emits turn-accurate synced ASS captions, and exports `turns_timeline.json` (ready for Phase 3 MuseTalk v1.5 lip-sync).
  - Retains uploaded pre-generated podcast audio (`podcast_source_key`) as an optional fallback.
- **Broadcast In-Studio Cutaways & Strict 3-Tier Hierarchy (`studio_podcast_cutaways.py` + `studio_podcast.py`):**
  - **Tier 1 — Verified Podcast Asset:** Strict `verified = true`, `negative_tags` hard-block, high confidence score, `exclude_restricted = true` on public renders, increments `usage_count`.
  - **Tier 2 — Contextual Pixabay B-Roll:** Broad intro/framing beats only (`popup_callout`, 3–6s) — NEVER substitutes generic stock for specific histology/anatomy concepts.
  - **Tier 3 — Live Studio Anchor:** Clean dynamic studio camera cuts with zero overlays when no strict match exists.
  - **3 Broadcast Display Modes** (provably clear of top-right LenxiQ watermark & bottom captions in both `16:9` and `9:16`):
    1. `showcase_panel` (Over-the-Shoulder Showcase Panel — default)
    2. `popup_callout` (Pop-Up Monitor Callout)
    3. `detail_pip` (Full-Detail Zoom + Live Host PiP)

---

## Phase 3 — Budget-Safe MuseTalk v1.5 Modal Lip-Sync (Complete)

**Goal:** Add realistic, affordable audio-driven lip-sync for talking characters without inflating GPU costs.

- **Shared Modal GPU Worker (`modal_worker/musetalk_engine.py`, registered in `modal_worker/wan_engine.py`):**
  - Runs **MuseTalk v1.5** (MIT code, ~4–6 GB VRAM) on **Modal L4** by default (**T4** fallback) with `scaledown_window=20` for **$0 idle cost**.
  - Lazily downloads and caches MuseTalk v1.5, SD-VAE, Whisper-tiny, and inference weights onto a persistent Modal Volume (`lenxiq-musetalk-weights`) on first run (never baked into image layers).
  - Exposes authenticated `POST /lipsync/submit` and `GET /lipsync/status` on the existing `lenxiq-wan22-engine` Modal FastAPI app, reusing `MODAL_ENDPOINT_URL` and `LENXIQ_MODAL_AUTH_TOKEN` with zero new secrets required.
  - Preserves upper-face stability with feathered lower-face elliptical blending (`blend_lipsync_face`) and outputs BT.709 limited-range (`tv`) H.264 MP4s (`encode_lipsync_h264`) plus measured `gpu_seconds` and `estimated_cost_usd`.
- **Selective Podcast Studio Routing & Zero-Drift Compositing (`studio_lipsync.py` + `studio_podcast.py`):**
  - Strictly filters active on-camera speaking windows via `select_podcast_lipsync_windows`: skips silence gaps, listener reaction shots, and off-camera frames; crops single-host slots (`host_slot_rect`) and composites lip-synced clips at exact millisecond PTS timestamps *before* `showcase_panel`, `popup_callout`, `detail_pip`, ASS captions, and the top-right LenxiQ watermark.
  - Local `(host_visual_hash, audio_turn_hash)` cache prevents double-billing on retries/re-renders; bounded retries on `{408, 429, 502, 503, 504}`, `$26.50` `modal_usage_ledger` cap enforcement, and graceful per-turn fallback to Phase 2 studio visuals.
- **Opt-In AI Cinema Talking Close-Ups (`ai_lipsync_enabled`, off by default):**
  - Applies MuseTalk only to beats explicitly marked `[TALK]` or `talking_closeup: true` using each beat's exact voiceover audio slice; skips gracefully (`status="no_face"`) without error if no clear frontal face is present.
- **Optional Future Upgrade:** **LatentSync 1.6** (512×512 on L40S) remains an optional future tier for short hero close-ups where maximum facial crispness is desired.

---

## Phase 4 — Remote LenxiQ MCP Server & Autonomous Production Loop (Complete)

**Goal:** Expose LenxiQ Studio safely to external AI assistants (**Antigravity**, **AntiGem**, **Jarvis**) via a remote MCP endpoint hosted on the existing Cloudflare Worker at $0 extra hosting cost.

- **Remote MCP Server (`app/api/mcp/route.ts` + `src/lib/studio-mcp.ts`) & Local `stdio` Bridge (`scripts/lenxiq-mcp-stdio.mjs`):**
  - Implements MCP JSON-RPC 2.0 over Streamable HTTP / Raw JSON-RPC (`POST /api/mcp`), SSE handshake (`GET /api/mcp`), and a zero-dependency Node 22+ `stdio` bridge (`scripts/lenxiq-mcp-stdio.mjs`).
  - Constant-time `Authorization: Bearer <LENXIQ_MCP_TOKEN>` authentication (`401` invalid, `503` unconfigured), pinned single-owner scoping (`LENXIQ_MCP_OWNER_EMAIL` -> `STUDIO_ALLOWED_EMAILS`), rolling 24h job cap (`LENXIQ_MCP_MAX_DAILY_JOBS`, default `5`), `$26.50` Modal budget gate, and full audit logging in `public.mcp_audit_logs`.
- **12 Scoped MCP Tools:**
  - Vault: `search_podcast_assets`, `get_podcast_asset`, `update_podcast_asset_notes` (strictly blocks `verified=true`).
  - Production: `estimate_podcast_cost`, `create_podcast_job`, `list_queue`, `get_job_status`.
  - Channel & Approve-First Loop: `list_channel_videos`, `get_video_performance` (YouTube Data API + YouTube Analytics API watch time & first-30s hook retention with graceful `scope_missing` / 48h `processing_lag` diagnostics), `stage_youtube_upload` (hard-enforced `privacyStatus="private"` + `publishAt >= +60m`), `propose_channel_optimization`, `list_optimization_proposals`.
- **Mobile Jarvis / MCP Approvals UI (`app/components/jarvis-panel.tsx` + `/api/jarvis/proposals/*`):**
  - Surfaced in **Studio Overview** with live MCP status badge, daily MCP job counter, copyable `/api/mcp` endpoint, YouTube Analytics scope badge, and 1-tap **Approve & Apply** / **Dismiss** actions backed by `public.channel_optimization_proposals` and `src/lib/studio-youtube.ts`.
- **Setup Guide & System Prompt:** Documented in `docs/JARVIS_ANTIGEM_SETUP.md`.

