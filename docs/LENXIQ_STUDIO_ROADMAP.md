# LenxiQ Studio Roadmap (4-Phase Architecture)

This document records the agreed 4-phase production architecture for **LenxiQ Studio** (`lenchingozi2-web/yt-automation-agent`) so future sessions, contributors, and MCP agents share one canonical plan.

---

## Core Guardrails (Apply Across All Phases)

- **Review-before-publish safety:** Videos render to a preview/master copy for explicit review and approval before YouTube upload.
- **Strict budget discipline:** Preserve Modal GPU caps (`$26.50` cap) and avoid unnecessary GPU time on static or off-camera segments.
- **No silent factual/visual substitution in educational content:** Medical/histology/anatomy cutaways must never display a misleading look-alike slide or unverified asset.
- **Cloudflare Worker compatibility:** All Studio Next.js API routes authenticate through `studioContext` and read runtime bindings via `runtimeEnv()`.

---

## Phase 1 — Semantic Podcast Asset Vault & AI Vision Auto-Labeler (Current)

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

## Phase 2 — Dual-Host Kokoro Podcast Engine & 3-Tier Cutaway Hierarchy

**Goal:** Upgrade Podcast Studio into a crisp, dual-host educational video engine with isolated speaker tracks and medically safe visual cutaways.

- **Audio Pipeline:**
  - Dual-host Kokoro TTS synthesizing **male + female isolated speaker tracks** with clean timing manifests (`speaker_a` / `speaker_b` turn timestamps) and broadcast loudness normalization.
- **Strict 3-Tier Visual Cutaway Hierarchy:**
  1. **Tier 1 — Verified Lecture Asset:** Query `podcast_visual_assets` (`verified = true`) using the Phase 1 semantic matcher + strict `negative_tags` exclusion. Display clean `caption_label` overlay when cut in.
  2. **Tier 2 — Contextual Pixabay:** Only when no verified lecture asset passes the confidence threshold and the beat benefits from safe general B-roll (avoiding inaccurate anatomical substitutes).
  3. **Tier 3 — Podcast Hosts:** Return cleanly to the active studio host framing (establishing wide / active speaker camera) whenever neither Tier 1 nor Tier 2 is a confident match.

---

## Phase 3 — Budget-Safe MuseTalk v1.5 Modal Lip-Sync

**Goal:** Add realistic, affordable audio-driven lip-sync for talking characters without inflating GPU costs.

- **Primary Model:** **MuseTalk v1.5** (MIT code, ~4–6 GB VRAM) deployed as a lightweight Modal GPU worker on **T4 / L4** GPUs.
- **Selective Application Rule:** Apply lip-sync **only** to active on-camera speaking turns (never during Tier 1 lecture slide cutaways, Tier 2 Pixabay B-roll, or silent listener shots).
- **Cross-Mode Reuse:** Reuse the same Modal lip-sync endpoint for AI Cinema talking beats when enabled, and optionally layer **LatentSync 1.6** (512×512 on L40S) later for short hero close-ups where maximum facial crispness is desired.

---

## Phase 4 — Remote LenxiQ MCP Server & Autonomous Production Loop

**Goal:** Expose LenxiQ Studio safely to external AI assistants (**Antigravity**, **AntiGem**, **Jarvis**) via a remote MCP endpoint.

- **Endpoint & Security:** `/api/mcp` hosted on the Cloudflare Worker, authenticated with a scoped `LENXIQ_MCP_TOKEN`, strict per-day spend/rate caps, and read/stage/render guardrails (preserving review-before-publish unless explicitly authorized).
- **Core MCP Capabilities:**
  - Browse and search verified `podcast_visual_assets` (including `exam_notes`, `primary_concepts`, and `negative_tags`) so script writers align explanations with available verified visuals.
  - Drive-to-script workflow: ingest lecture PDFs/slides/notes from Google Drive -> draft grounded scripts/podcast dialogues -> stage renders in Studio Queue.
  - YouTube staging & analytics feedback loop: inspect performance metrics and feed high-retention topic insights back into Daily Briefing and future scripts.
