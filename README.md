# LenxiQ Studio — autonomous YouTube production

The Next.js dashboard queues video jobs in Supabase, while a GitHub Actions Python worker generates speech, footage, captions, thumbnails and full-quality video files. Uploading to YouTube requires an explicit review and approval.

## Narration stack (November 2026)

**Primary: Kokoro ONNX CPU (offline).** This is a local speech model on the GitHub Actions worker, not a paid speech API. No Gemini or Edge TTS requests are made during successful Kokoro narration. The default voice is `am_michael`, an American English male speaker. The FP16 Kokoro model and voice embeddings are downloaded once from the upstream release, verified using hardcoded SHA-256 checksums, and cached between Actions runs.

**Fallback: Edge TTS, then Gemini neural speech.** These are only attempted if offline Kokoro is unavailable or fails. If the provider changes, Studio regenerates the *entire narration track* with one speaker; it does not insert visibly different voices halfway through a video. Both online providers have their own service limitations.

The upstream Kokoro ONNX Python implementation is MIT licensed, and its model is Apache-2.0 licensed. See [thewh1teagle/kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) for the official package and model release.

### Worker setup

The normal `studio_worker.yml` automatically installs `requirements-kokoro.txt`, restores the cached model in `.kokoro-models/`, downloads missing assets with verification, and checks queued jobs before doing any heavy installation.

To verify manually on a CPU machine with Python 3.11 and FFmpeg:

```bash
pip install -r requirements.txt -r requirements-kokoro.txt
python studio_kokoro.py --prepare
python studio_kokoro.py --smoke
```

The smoke check synthesizes real speech, verifies non-silence and intact captions, and checks longer multi-fragment narration. It does not create, delete or upload a Studio production.

To configure a different single voice for future videos, set `STUDIO_KOKORO_VOICE` in the **worker environment** to one of the supported Kokoro English voices, for example `af_heart`, `af_bella`, `bf_emma`, `am_michael`, or `am_fenrir`. `STUDIO_KOKORO_SPEED` defaults to `1.0` (supported `0.85–1.15`). Do not configure a voice that changes mid-video.

### Review and retry

A script is preserved when generation fails, and an unfinished video does not upload automatically. After a narration failure, select **Retry render** on the same production. Do not delete and paste the script again. A new GitHub Actions worker will use Kokoro as its primary voice when the checked model is present. Finished videos retain one manual YouTube approval and the private full-resolution master; preview files may be smaller for browser playback.

**Limitations:** Offline voice synthesis uses GitHub Actions CPU time and storage caching even though it does not use API speech credits. Full-length videos still depend on available media storage and rendering capacity. Model voice quality is subjective; the smoke check validates audio output and timing rather than guaranteeing every word is perfectly pronounced.

## Custom Creation and Cloudflare R2

The Studio composer has a separate **Custom Creation Mode**. It opens the pre-render editor before queueing so scenes can select private `custom-clips/` stills or clips, audio-library music, and a reusable avatar (`Off`, `PiP`, or `Full-Scene`). Scene overrides support custom images (Ken Burns), looped/trimmed clips, full-scene avatar, or Pixabay visual fallback. Custom-mode music is mixed at -20 dB with narration side-chain ducking and final `loudnorm=I=-16:TP=-1.5:LRA=11`; custom video encoding uses 30 fps, `veryfast`, and CRF 23. Kokoro remains the worker's primary narration engine.

Before enabling R2, apply `supabase/migrations/20261213020000_r2_assets.sql`, create a private Cloudflare R2 bucket, and set `CLOUDFLARE_R2_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY`, and `CLOUDFLARE_R2_BUCKET_NAME` in the Next.js server environment and as GitHub Actions secrets. Never expose those values with a `NEXT_PUBLIC_` prefix. The R2 asset API applies a hard cap of 9,663,676,416 bytes, marks low-priority custom clips at the 8,053,063,680-byte soft threshold, protects `avatars/`, `audio-library/`, pinned assets, and assets referenced by pending/rendering jobs, and evicts only the requested eligible tiers. The worker mirrors completed renders into `renders/`; configure `r2-lifecycle.json` as the bucket lifecycle policy so only `renders/` expires after seven days. R2 bucket CORS must allow the Studio origin if browser-direct upload is later enabled; current uploads go through the authenticated Studio API.

The Supabase inventory migration is included but is not applied automatically by a code push. Uploads to `podcasts/` can be attached in the custom editor and are deleted by the worker after the render completes successfully.
