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
