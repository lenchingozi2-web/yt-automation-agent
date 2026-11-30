# Studio operations

The dashboard and scheduled producer use one Supabase `videos` queue and one FFmpeg renderer.

- Daily production: 08:17 UTC (09:17 Nigeria), with retries at 10:17 and 12:17 UTC. A deterministic daily job ID prevents repeated runs from generating duplicate videos. Default: one 60-second portrait video per day within the six-video daily allowance shared with manual production. GitHub schedules can start late.
- The daily producer dispatches the render workflow with its short-lived repository token, so queue polling does not cancel scheduled production. Daily topics use the LenxiQ brand pillars and exclude recent video titles. Generation uses current Groq production chat models for speed, with available Gemini text models as fallback. There are no interactive approvals or repository history commits in CI.
- Manual Generate video saves the job on the server before responding. Review mode opens the scene editor. The worker checks the queue on its fallback schedule; an optional Vercel GH_PAT/GITHUB_TOKEN with Actions write access enables immediate dispatch.
- Narration uses `en-US-AndrewMultilingualNeural` at `+3%` speed and `-3Hz` pitch by default. EDGE_TTS_VOICE, EDGE_TTS_RATE and EDGE_TTS_PITCH can override these settings. Fixed gain retains natural emphasis, with true-peak headroom. Recovery keeps the same voice and smooths joins in the gaps around speech. Captions use real word boundaries.
- Visuals: exclusively Pixabay video, new shots about every five seconds, clip ID deduplication within a video, fresh relevant visuals prioritized across recent productions, subtle camera movement. Long pasted narration is split without deleting words. No blank canvas or unrelated generated image fallback. Footage tags and sampled frames reject unkeyed green-screen, countdown and subscription graphics; health videos use relevant clinical/technology footage. Captions use the actual output dimensions and portrait-safe margins.
- Rendering explicitly maps narration and excludes footage audio. Every scene, joined master and compressed preview is checked for audio, duration, decoding and silence. Audio uses stereo AAC at 48 kHz. MP4s include faststart metadata for streaming.
- The renderer fits narration and captions to the saved target at frame precision. It checks the MP4 dimensions and runtime before saving it. Scripts that would require more than a 20% slowdown or 25% speedup need a closer target or an edit.
- The saved JPEG matches the rendered aspect ratio. Rendering, YouTube visibility, and thumbnail acceptance are recorded separately. Approved videos request public visibility, and the worker records the visibility returned by YouTube. Delayed thumbnails retry independently of the video upload.
- Upload failures retain the MP4. Transient failures back off, with at most five automatic attempts. Expired/revoked OAuth sets `auth_required`, shown in the dashboard. After renewing YOUTUBE_TOKEN_JSON in GitHub repository secrets, Retry YouTube upload reuses the saved MP4.
- Worker drains up to three queued videos per run. Failed renders retry up to three times. Heartbeats recover interrupted jobs after two hours. Failed rendering exits nonzero so Actions reports the error.
- Schema compatibility: operational metadata lives in the first scene's `_studio` JSON when dedicated columns do not exist. No unrelated Supabase database is modified.

## Storage and retention

Previews stay below the Supabase Free 50 MB object limit. If a full-resolution render exceeds it, the worker saves the master in private 32 MB parts and makes a smaller review copy. YouTube uploads and scene revisions reassemble and verify the saved master. The worker checks previews, thumbnails and masters against a 900 MiB internal budget (~944 MB), leaving safety headroom below the 1 GB Supabase Free allowance. The large Studio copies are deleted after a confirmed YouTube upload. After custom thumbnail confirmation, the thumbnail and queue entry are removed, retaining a small upload-history record. Cleanup is retried at midnight WAT (23:00 UTC), when the production allowance resets. Unpublished media and in-use revision sources are retained. Before attempting to save any joined, validated MP4, the worker creates an authenticated encrypted recovery copy. A failed storage write retains that copy in the bounded Actions recovery cache; retries resume at saving rather than regenerating narration or scenes. On successful durable master recording, the local recovery copy and superseded caches are removed. Cache retention or eviction can make an old backup unavailable; the worker will not silently regenerate a checkpointed production. Public renders/thumbnails buckets retain the existing application's access model. Masters are uploaded as Actions artifacts only for private repositories; this repository is public.

## Configuration

Vercel: NEXT_PUBLIC_SUPABASE_URL, NEXT_PUBLIC_SUPABASE_ANON_KEY, SUPABASE_SERVICE_ROLE_KEY, STUDIO_ALLOWED_EMAILS, GEMINI_API_KEY. Optional GH_PAT/GITHUB_TOKEN for immediate worker dispatch.

GitHub: NEXT_PUBLIC_SUPABASE_URL or SUPABASE_URL; SUPABASE_SERVICE_ROLE_KEY or SUPABASE_KEY; PIXABAY_API_KEY; GEMINI_API_KEY and/or GROQ_API_KEY. YOUTUBE_TOKEN_JSON enables approved YouTube uploads, with public visibility requested by default. Set STUDIO_OWNER_USER_ID as a repository variable only if the existing queue does not identify a single owner.

`studio_health.py` checks the actual schema, storage, credential refresh and aggregate production state without printing credentials or row contents. `studio_smoke.py` creates a disposable two-scene video, validates audio and stored media, and deletes its test row/files; it never uploads to YouTube.

## Validation

Run npm lint/build, Node tests in tests/studio.test.ts, Python unittest discovery for test_pipeline.py, and the thumbnail/retention checks. Media tests use stereo stock audio against mono narration and assert actual output frequencies and visual cuts. Run the real render smoke workflow for cloud credentials and providers.
