# Jarvis Operational Journal

> Concise human-style handoff log updated by Jarvis at the end of every scheduled (GitHub Actions) or interactive (AntiGem) run.

## Initialized — 2026-12-31
- Wired shared `JARVIS_BRAIN.md`, persistent `memory/jarvis_state.json`, non-blocking async state machine, keyless Google Drive text-only reader (`1tKomCgOGAAhgeOvMwnBLp4CeqH4TjI4O`), 5-day MB course rotation, teaser-short derivation from uploaded Auto long videos, analytics/organic optimization loop, and 6-hour GitHub Actions workflow (`jarvis_agent.yml`).
- Hard guards active: ZERO YouTube Promotions package, NO auto Custom Video / AI Cinema, +60m private-to-public scheduling buffer, read-only Drive access, manual thumbnail override protection.
- Waiting on one-time WIF/OIDC repo variables (`GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`) and `LENXIQ_MCP_TOKEN` / `GEMINI_API_KEY` secrets to activate live Drive ingestion and automated scheduling.

## WIF & Read-Only Drive Folder Configured — 2026-12-31
- Cloud Shell confirmed GCP WIF is `ACTIVE` on project `project-8d606356-f1fd-48ec-96c` (`254746005994`), pool `github-pool`, provider `github-provider` (default audience, repo condition `assertion.repository == 'lenchingozi2-web/yt-automation-agent'`).
- Service account `lenxiq-drive-reader@project-8d606356-f1fd-48ec-96c.iam.gserviceaccount.com` verified with `USER_KEYS_COUNT=0` (keyless only) and granted Viewer access on root MBBS folder `1zeqZMXAzpxP4hes2khmrY4-__SCbfG-B`.
- Pushed `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`, and `JARVIS_DRIVE_FOLDER_ID` GitHub Actions variables; wired `JARVIS_DRIVE_FOLDER_ID` override and read-only dry-run Drive listing probe.

## YouTube OAuth Cleared & TTS `/api/tts/v1` Live — 2026-12-31
- Minted Personal Mode YouTube OAuth2 token with `youtube.upload`, `youtube`, and `yt-analytics.readonly` scopes, verified `refresh_token` refresh grant, and updated GitHub Actions secret `YOUTUBE_TOKEN_JSON` (no secrets logged).
- `Studio integration probe` run `53048420573` passed with zero `BLOCKED` errors (`OK: YouTube credentials refreshed successfully`).
- Note: Cloudflare Worker `lenxiq-studio` also stores `YOUTUBE_TOKEN_JSON`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `YOUTUBE_REFRESH_TOKEN` as Worker secrets — sync them via Cloudflare Dashboard / Wrangler / `cf` when ready so live MCP YouTube Analytics uses the same Personal Mode token.
- Fixed Jarvis Voice Output HTTP 404 on `/api/tts/v1` by adding `app/api/tts/v1/route.ts` and CORS/OPTIONS handling across `app/api/tts/v1/audio/speech/route.ts` and `src/lib/studio-tts.ts` (`e650eca`, deployed as CF Worker version `d7a73d54-4e04-4f79-905d-cd4643661204`).
- Verified live `POST /api/tts/v1` and `POST /api/tts/v1/audio/speech` both return `HTTP 200` with `audio/mpeg` (`9561` bytes, `x-lenxiq-tts-speaker: orion`, `access-control-allow-origin: *`).

## Cloudflare Worker Secrets Synced & Voice Routes Hardened — 2027-01-01
- Synced `YOUTUBE_TOKEN_JSON`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `YOUTUBE_REFRESH_TOKEN` on `lenxiq-studio` to Personal Mode OAuth client `13049438132-...` (matching GitHub Actions `YOUTUBE_TOKEN_JSON`) and deleted the temporary `0600` file in `$TMPDIR`.
- Confirmed all 15 secrets (including `GEMINI_API_KEY`, `LENXIQ_MCP_TOKEN`, R2, Supabase, and YouTube) plus `AI` and `ASSETS` bindings are active on `lenxiq-studio`.
- Verified live `jarvis_mcp:list_channel_videos` (`ok: true`, `channel_id: UCIVB-T9CEXzJ4W8bImcb-AQ`, `client_id: 13049438132-...`) and `jarvis_mcp:get_video_performance` (`pR09seEZ8DU`, `analytics_status: "ok"`, 393 min watched).
- Hardened `/api/tts/v1*` endpoints against red client errors: added `GET /api/tts/v1` (health/binding info), `GET /api/tts/v1/models` (OpenAI-compatible list), `GET /api/tts/v1/voices`, `body.text` fallback, `GET` CORS method, and trailing-slash normalization in `cloudflare-entry.js`.
- Flagged malformed URL spotted in Cloudflare telemetry (`antigravity-client/2.42.0` hitting `/api/mcp](https://lenxiq-studio.lenxiq.workers.dev/api/mcp` → `404`/`308`).

## MCP Wiring Across Agents — 2027-01-01
- Wired `jarvis_mcp` (local AntiGem bridge) and `lenxiq-studio` (Studio MCP) into every AntiGem agent so switching agents keeps Jarvis tools: OpenCode bridge (`OPENCODE_CONFIG`) + global config, Codex `config.toml`, Claude `~/.claude.json`, Gemini `settings.json`; Antigravity `mcp_config.json` verified already intact.
- DeepSeek/DSH has no standalone MCP file — its Claude Code/Codex subagents inherit the wired configs above. No MCP definitions were found in SharedPreferences (`jarvis_prefs.xml` etc. hold agent selection only).
- All files validated with real JSON/TOML parsers; `opencode mcp list` shows both servers connected. No token/header values were printed or journaled.
- Hard guards unchanged: zero Promotions, no auto Custom Video/AI Cinema, keyless WIF/OIDC, Drive read-only, +60m buffer, thumbnail protection.

## Two-Tier Voice Routing Wired — 2027-01-01
- Inspected all 67 `jarvis_mcp` tools live. Delegation core recorded in `JARVIS_BRAIN.md` §8 + `docs/JARVIS_ANTIGEM_SETUP.md` §5 prompt: fast voice answers greetings/voice-checks/quick/status directly via `jarvis_speak` (1–2 sentences, no file reads); all coding/deploys/research/Studio jobs get a 1-sentence ack then immediate `jarvis_task_start` (full request as `goal`, worker told to load BRAIN + `memory/` first and update `memory/` before finishing); status via `jarvis_task_list`/`jarvis_task_get` on ask only (no polling, `<jarvis_events>` on completion); results via `jarvis_read_chat(id=task_id, role="assistant", limit=1)`.
- No standalone OpenCode skill file exists for Jarvis voice — BRAIN (via AGENTS.md) + setup prompt are the loaded files. Hard guards unchanged.

## Voice Routing Verified for OpenCode — 2027-01-01
- Reconfirmed the live 67-tool `jarvis_mcp` catalog and task handoff names. Kept the strict fast/work/completion rules in `JARVIS_BRAIN.md` §8 and the setup prompt, and added them to repository `AGENTS.md`, which OpenCode loads. Dispatch uses `jarvis_task_start`; no waiting or polling; completion sync requires both Jarvis memory files.
- No credentials were used, stored, or added to files. Hard guards remain unchanged.

## Heavy Worker Explicitly Selected — 2027-01-01
- Updated `JARVIS_BRAIN.md` §8, active `AGENTS.md`, and the setup prompt to pass `agent=codex`, `model=gpt-6-luna`, `effort=high` to `jarvis_task_start`; this avoids the app's OpenCode new-chat default routing work back to the fast voice model. Codex is enabled and GPT-6 Luna selected. Claude requires sign-in, so it was not chosen.

## Six-Times-Daily Scheduler Activated — 2027-01-01
- Activated GitHub Actions cron `0 0,4,8,12,16,20 * * *` UTC = `01:00, 05:00, 09:00, 13:00, 17:00, 21:00` Africa/Lagos; first upcoming slot at `2027-01-01T05:00:00+01:00`. Scheduled completion status records slot, last/next time, status, run id, and appends a journal entry.
- Dry-run workflow `53082659783` succeeded on `main`: keyless WIF auth succeeded; read-only Drive probe found six course folders, 2 text-eligible files per course, 0 unmapped; planned Anatomical Pathology podcast 1/2 and auto-long tickets in memory only. No job was queued or uploaded.
- Boundary: hosted GitHub Actions can access LenxiQ Studio and keyless read-only Drive but cannot access AntiGem phone-local `jarvis_mcp` (`127.0.0.1`), so scheduled runs are the Python/Gemini orchestrator, not Codex task chats. Do not claim app-control MCP access.

## Phase 1 Production and Voice Release Prepared — 2027-01-01
- Resumed the in-progress Phase 1 changes: fixed course order in persistent state, initialized the concept ledger, and made missing upload release times default to a private upload scheduled for upload completion +60 minutes.
- Python compilation, JSON parsing, generic dry-run, and the 13:00 WAT scheduled-slot dry-run succeeded. The 13:00 slot selects Auto-Long only; this local dry-run skipped queueing because Studio/Supabase/model credentials were not configured in this shell. `pytest` is unavailable here; standard-library unittest remains available for targeted checks.
- No Drive writes or Studio jobs were made. Phase 2 API/table work remains excluded.

## Phase 2A Cloud Engine Prepared — 2027-01-01
- Added quota-reserved channel hygiene helpers, playlist caching/attachment, safe snippet-preserving SEO fill, Short funnel comment reminders, comment signal dedupe, analytics snapshot and growth radar persistence, plus priority alert writes.
- Python compile, JSON parse, helper tests (3/3), whitespace check, and local dry-run passed. Hosted dry-run `53151277003` completed successfully on commit `b98a72f63b03c13e486439512a8330e70cd59afa`; no video jobs were queued.
- Direct YouTube calls at 17:00 require `YOUTUBE_TOKEN_JSON` in the Jarvis workflow environment, which is not currently passed by that workflow. Until wired, those API operations fail closed and the maintenance pass writes an action-needed alert when Supabase/MCP access is available.
- Phase 2B PWA/API edits and the unrelated nightly research workflow remain out of the Phase 2A staging set.

## Run 2027-01-01 13:53 UTC — Anatomical Pathology (scheduled 13:00)
- Day (Africa/Lagos): 2027-01-01 | Active MB course: Anatomical Pathology | Mode: scheduled
- WAT slot 13:00: auto_long
- Skipped auto_long (Supabase/GEMINI_API_KEY not configured).

## Phase 2B Final Stretch Shipped — 2027-01-01 15:56 WAT
- Wired `YOUTUBE_TOKEN_JSON` (same repo secret as Studio worker jobs; `jarvis/phase2.py` reads it) into `jarvis_agent.yml`, unblocking the 17:00 WAT hygiene and 21:00 WAT analytics direct YouTube passes.
- Finished real Web Push: edge-safe VAPID (ES256 JWT) + RFC 8291 aes128gcm sender in `src/lib/jarvis-push.ts` (Web Crypto + BigInt P-256 public-point derivation; no Node-only `web-push`), authenticated push-send route (Studio owner or JARVIS_PUSH_TOKEN/LENXIQ_MCP_TOKEN shared secret), `Enable Jarvis Alerts` PWA flow, and the tap-to-alert voice drawer (spoken summary via Web Speech, action_url, mic/text reply saved back to `jarvis_alerts`).
- Orchestrator `write_alert` now relays critical/action_needed/opportunity alerts to the Studio push-send endpoint (best-effort, never blocks the run clock).
- Event wakeups: cron sweep also fires `render_completed`/`render_failed`; quota-full paths fire `quota_warning`; `GH_DISPATCH_TOKEN` is now the first-choice dispatch token (existing tokens still work). All fail gracefully when unset.
- Verified: Python compile + YAML parse OK; full ESLint + `tsc --noEmit` clean; existing wakeup/dispatch node tests pass; push crypto round-trip (VAPID signature + RFC 8291 decrypt) passed locally. The vinext/workerd Worker build cannot run on this Android arm64 shell (workerd unsupported platform) and no Cloudflare auth is present here, so deployment is via `npm run deploy:vinext` from a desktop/CI shell; the push to `main` triggers the Cloudflare preview workflow build checks.
- Boss Lenchi one-time setup still needed: set Worker secrets `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`, `GH_DISPATCH_TOKEN` (optional GitHub secret `JARVIS_PUSH_TOKEN`), then tap Enable Jarvis Alerts in the installed Studio PWA.
- Hard guards unchanged: no Promotions package, no auto Custom Video/AI Cinema, keyless read-only Drive, private +60m schedule, manual thumbnail protection, offline Kokoro. `.github/workflows/nightly_research.yml` left unstaged as instructed.

## Stuck Queued Podcast + Mobile Polish Fix — 2027-01-01 19:45 WAT
- Root cause: Phase 2B made GH_DISPATCH_TOKEN (Contents-only fine-grained) first-choice for workflow_dispatch too; GitHub returns 403 for workflow_dispatch without Actions permission, dispatchStudioAction swallowed it server-side, the */10 cron used the same wrong token and its failure was uncaught in cloudflare-entry, and the GH schedule backstop did not fire. The 18:56 WAT podcast stayed pending.
- Fix: strict token separation — STUDIO_GITHUB_DISPATCH_TOKEN (Actions RW) only for workflow_dispatch; GH_DISPATCH_TOKEN only for repository_dispatch. Cron queue failures now logged; Queue tab shows a visible warning when a job waits >10 min; missing workflow token is named in the queue response note.
- Unstuck manually via gh workflow dispatch: run 53181889546 probe passed, render running for job 6575478a-d30f-4c6a-9dfb-78c5fef4bf4e.
- Mobile polish: Cutaway/display selectors now a wrapping grid (no clipped pills), Create form gets bottom clearance so the sticky action bar never covers inputs, MCP endpoint collapses behind a toggle when configured, Jarvis Alerts / Pending Approvals separated with a Strategy & Optimization label.
- Boss action still needed if his STUDIO_GITHUB_DISPATCH_TOKEN was replaced by the Contents-only token: ensure the Worker secret STUDIO_GITHUB_DISPATCH_TOKEN holds an Actions read/write token. Hard guards unchanged; nightly_research.yml untouched.

## Podcast Quality Rebuild (Modules 1-5) — 2027-01-01 21:05 WAT
- Run 53181889546 log proof: "[podcast:lipsync] MuseTalk batch failed (MuseTalk Modal batch timed out.); fell back to Phase 2 visuals" + selected=21 rendered=0 fallback=21 cost=$0.0000. Root cause: flat 300s poll cap for a 21-clip batch on a cold Modal container; one mega-batch timeout discarded every turn. Fix: batches of 8, poll budget scales (300s + 150s/clip, max 1800s), one warm retry; failures now written to the job's visible progress note.
- Renderer: dark cinematic charcoal studio (gradient + warm/cool glows, no brown slats/dots), both hosts grounded behind a desk front, wide two-shot anchor with push-ins only on sustained turns, subtle breathing sway on plates, title bar/waveform off by default, width-aware 2-5-word captions over the desk.
- Dialogue/audio: NotebookLM co-discovery prompts in BOTH jarvis/orchestrator.py acts and Studio researchedDraft (podcastDialogue); [interrupt] parsing + speaker-label normalization; overlapping mix (-120..-280ms ducked tails, backchannels on top) with placement-accurate timelines.
- Visuals (Module 5): beat_visual_intent (concept/organ/subject/mode), strict gate (strong exact concept/synonym match + score floor + organ agreement + subject depiction), Pixabay only on broad non-clinical beats with 2-word queries, otherwise programmatic concept cards; every decision logged [podcast:visual].
- Verified: podcast phase2 tests pass incl. real FFmpeg 16:9+9:16 renders; lipsync client tests pass locally except pre-existing env gaps (fastapi/httpx not installed on this shell; CI installs deps). tsc + full ESLint clean. Jarvis podcasts already dispatched 16:9 via MCP; locked in JARVIS_BRAIN.
- Recommendation recorded: generating two 5s reusable seated-host Wan2.2 loops once (~$0.20) would give true body motion forever; current breathing drift + MuseTalk is the $0 baseline.

## Production Paused + Host Loop Generation Authorized — 2027-01-01 21:00 WAT
- production_paused=true set in memory/jarvis_state.json; orchestrator Phase 0 sweep still runs but scheduled/auto generation, teaser inserts, retries and 17:00 hygiene writes are gated off. Manual Studio renders unaffected. Live queue check: zero pending/rendering jobs.
- One-time Modal Wan2.2 pass authorized (~$0.60 ceiling): scripts/generate-studio-host-loops.py generates 4 seamless seated-host loops grounded on existing avatars (new explicit image_url i2v support in wan_engine), stored permanently under R2 podcast-assets/host-loops/ (never renders/), idempotent via manifest.json. Runs via studio_host_loops.yml workflow_dispatch with GitHub secrets (no local credentials on this shell).

## Permanent Host Loops Stored + Pause Live — 2027-01-01 21:25 WAT
- production_paused=true verified on main (9dc4cbc): 01:00 WAT auto-podcast will complete Phase 0 sweep only and queue nothing. Queue check at pause time: zero pending/rendering jobs; Boss's completed items untouched.
- One-time Wan2.2 pass complete (run 53194245700): 4 seamless loops generated from the seated avatars (new explicit image_url i2v in wan_engine, deployed via modal_deploy action=deploy), crossfade-looped, normalized 1920x1080@24, stored PERMANENTLY under podcast-assets/host-loops/ in lenxiq-custom-assets (never renders/) with manifest.json; every object HeadObject-verified. Successful-run Modal cost $0.0479 (86.7 GPU-s); ~$0.012 from one clip in the failed ffmpeg-missing attempt; first attempt OOM at 1280x704 cost $0 reported. All-in well under the $0.60 ceiling.
- Compositor wiring (201af1d): loop plates preserve static plate geometry (wide anchor: active speaker speaking loop + listening co-host; med/tight/OTS/lower from speaking loops), desk-front grounding overlay, MuseTalk crops taken from speaking-loop frames, clean fallback to static plates if R2 loops unreachable. Synthetic-loop smoke render passed locally (1920x1080). Podcast FFmpeg suite passes.
- Next step for Boss Lenchi: run one 60s 16:9 manual Studio test render (lip-sync on) and check Queue progress; unpause by setting production_paused=false in memory/jarvis_state.json when satisfied.

## Run 2027-01-01 21:56 UTC — Anatomical Pathology (scheduled 17:00)
- Day (Africa/Lagos): 2027-01-01 | Active MB course: Anatomical Pathology | Mode: scheduled
- WAT slot 17:00: maintenance/review only
- Production paused — 17:00 channel-hygiene writes skipped.

## Scheduled run 2027-01-01T21:00+0100 — success
- GitHub Actions scheduled slot finished with status `success`.
- Last run: 2027-01-01T22:56:58.030111+01:00 | Next run: 2027-01-02T01:00:00+01:00.
- Run id: 53205656700.

## Render Speed, PWA Cache & Mobile Lockdown — 2027-01-01 23:46 UTC
- Profiled the wedged Aspirin render (job 974c316f, actually **9:16**/134s, not 16:9) from run logs: runner setup ~127s, Kokoro TTS+overlap mix 65.6s, cutaway match 4.6s, host-loop downloads ~6s, plates 1.8s, loop-plate build 26s, lip-sync prep (slices+video crops) ~3s, picture encode 134.9s, mux 5.2s, storage save ~6s. MuseTalk Modal batches **never returned** in three runs (old code: 1500s poll timeout + warm retry per batch = 50min/batch; new concurrent code: both batches still poll-timed-out at 1500s/1350s, rendered=0, $0.00). Job completed successfully on moving loop plates (heads/bodies move; mouths not lip-synced) with exact errors in the log.
- Root causes fixed on `main` (e8bd071 + 80901a6 + e247221 + 8207dba): MuseTalkEngine Modal `timeout=300` killed 8-clip batches mid-render → 1200s; batches now run 2-concurrent (Modal container cap) with main-thread ledger reconcile, 4 clips/call (video sources are heavier per clip), 3600s presigned URLs (was 900s, expiring mid-queue), retry only fast non-timeout failures, per-turn single retries removed, poll budget 240+200/clip, and an overall lip-sync wall-clock cap `clamp(180+20s/window, 300s, 900s)` so a hung Modal can never hold a render hostage again. Freeze bug fixed: lip-sync now receives cropped **video** from the composited loop plate (was a single PNG still repeated per frame; Modal engine now also detects faces every 12th frame and caches blend masks). Encodes: loop plates + final + avatar path → `veryfast`/`crf20`/`-threads 0`, motion-chain resampling → bicubic. Every stage now prints `[podcast:timing]` wall-clock lines; worker prints Kokoro/cutaway timings too.
- PWA: `sw.js` v6→**v7 live** (Cloudflare deployment 22:17:15Z verified via workers.dev): network-first for navigations and `/_next` chunks (cache only as offline fallback), API never intercepted, activate purges ALL non-current caches + `clients.claim()` + client notify, `skipWaiting` kept; page registration now calls `update()` and reloads once on `controllerchange` (only if previously controlled); `public/_headers` forces `no-cache, no-store` on `/sw.js` (verified live).
- Mobile: `overflow-x: clip` + `max-width:100%` locked on shell/workspace/dialogs/drawers/review containers; `min-width:0` on filters/queue-search/chip rows (Queue filters were expanding the page at 481-767px); Review Script source URLs wrap, picker labels ellipsize, editor fields single-column ≤480px, host-preview grid locked; podcast Cutaway/Display/Lip-Sync grouped into collapsible **Studio & Visual Settings** accordions with 1-line summaries in both Create (`16:9 · Verified Assets + Pixabay · Showcase · MuseTalk On`) and Review Script; Overview breathing room (`gap:16px`, card/row padding 14-16px). Assets `object-contain` untouched.
- Verified: `tsc --noEmit` clean, full ESLint clean, Python compile OK, podcast/lipsync unittest suites pass incl. real FFmpeg renders (3 pre-existing phone-env errors: no fastapi/httpx; 1 pre-existing bt709 tag assertion on this shell's ffmpeg, reproduced on stock code). Cloudflare preview checks + Studio checks green; Modal redeployed (timeout/engine opts live). Wedged runs 53197952660/53209725872 cancelled; job reclaimed via stale-heartbeat, then reset to pending via SQL for the final traced run. `production_paused=true` throughout; `.github/workflows/nightly_research.yml` left unstaged/untouched.
- Follow-ups for Boss: (1) MuseTalk Modal calls still exceed 25min — needs Modal-side log/weights investigation (GPU queue vs load hang vs CPU fallback); until then lip-sync is time-boxed and loop plates carry motion. (2) MCP `create_podcast_job` fails `user_id` null (pre-existing). (3) Re-run a manual lip-sync test from the UI when Modal responds promptly; unpause production only when satisfied.

## Broadcast-Grade Podcast Studio Overhaul (Phases 1–5) — 2027-01-02 01:54 UTC
- Shipped full 5-phase architectural overhaul on `main` (`9347703`, `7455406`, `ecd8aaf`, `5ed005e`); `tsc --noEmit`, full ESLint, `Studio checks` (`53228513757`), `Studio Cloudflare preview checks` (`53228513690`), and Cloudflare `sw.js` (`studio-v8`) live verified.
- **Phase 1 (Parser & Dual-Voice Isolation):** Root-caused the leaked `"HOST_B:"` / single-voice bug to `src/lib/studio-import.ts` joining pasted dialogue lines with spaces (`b.lines.join(" ")`) and `studio_podcast_engine.py` only matching line-start labels. Fixed inline multi-turn splitting across `studio-import.ts`, `studio-mcp.ts`, and `studio_podcast_engine.py`, extracted `[interrupt]`/`[backchannel]`/`[pause]`/`[laughs]` metadata, enforced a deterministic zero-leak sanitizer across TTS, ASS captions, and cards, guaranteed strict male/female voice isolation with `[podcast:voices]` telemetry, and locked strict line-per-turn NotebookLM formatting into `jarvis/orchestrator.py`, `src/lib/studio-research.ts`, and `JARVIS_BRAIN.md`.
- **Phase 2 (Unified 16:9 Dark Studio & Zero Hazy Wave):** Defaulted Podcast Studio to 16:9 everywhere (`composer.tsx`, APIs, MCP, orchestrator). Replaced split-screen host boxes + striped bottom panel with ONE continuous dark charcoal studio room, shared foreground dark desk + dual broadcast mics + dark laptops, feathered perimeter alpha mattes on host loops, deleted translucent `xfade` crossfading and synthetic FFmpeg sinusoidal sway, and refreshed the 4 permanent loops under R2 `podcast-assets/host-loops/` (`53228531029`, `$0.0476`, `86.0` GPU-s, HeadObject-verified).
- **Phase 3 (Modal MuseTalk v1.5 Live Fix):** Live `modal app logs` + `modal volume ls` (`53224452760`) proved the exact root cause of the 25-minute `$0.00` hangs: `MuseTalkEngine` was pinned strictly to `GPU_L4` (out of capacity) while `lenxiq-musetalk-weights` was empty. Pre-cached 3.4 GB MuseTalk v1.5 weights (`53228520519`), switched `MuseTalkEngine` to ordered GPU fallback `["L4", "A10G", "T4", "L40S"]` + async `call.get.aio(timeout=0)` + lower-face color/gamma harmonization (`53228525702`). Live 1-clip smoke test (`53228949102`) passed in **44.1s** (`rendered=1`, `gpu_s=19.564`, `$0.005986`, valid H.264 MP4).
- **Phase 4 (Editorial Visual Director):** Fixed single-letter/generic-token false match (`"M cells"` matching `"cells"`), deleted raw-transcript card generation, enforced `studio_only` for banter/reactions/questions, and shipped minimalist editorial `comparison` / `pathway` / `bullets` graphics + batched LLM distillation.
- **Phase 5 (MCP `user_id` + Dispatch Fix & Live 16:9 Proof):** Fixed `create_podcast_job` resolving owner `user_id` via Supabase Auth Admin + stopped passing `video_id` into `dispatchStudioWorker(thumbnailVideoId)` (which had routed new MCP jobs to `--retry-thumbnail`). Live auto-dispatched 16:9 verification job **`cb416a53-e26f-4d18-99db-fafa06eaa7f8`** (`53231281430`) completed in **282.1s** (`109.3s` final MP4): `host_a(am_michael)` 6 turns (`74.5s`, 67.7%) / `host_b(af_heart)` 6 turns (`35.5s`, 32.3%) + 7 overlaps, **15/15 MuseTalk lip-sync rendered** (`166.42` GPU-s, `$0.0509`, 0 fallbacks), Turn 5 matched verified `platelet aggregation` (`e0ff8a3d-bfa3-498c-9663-86d19dc5a571`), Turns 7/9/10 rendered clean editorial graphics, all banter turns stayed `studio_only`.
- Guardrails honored: `production_paused: true` kept intact awaiting Boss Lenchi's approval in Queue → Review; `.github/workflows/nightly_research.yml` left unstaged and untouched; zero secrets logged.
