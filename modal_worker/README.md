# Optional Wan2.2 Modal engine (Stage 5 operational reference)

This directory is an **isolated prototype**. It does not replace or alter the current Auto Video, Custom Video, Podcast Studio, GitHub Actions worker, or Studio UI. The `/submit` and `/status` endpoint is not wired into Studio yet.

## Verified checkpoint and loader choice

Selected pinned Hugging Face snapshot:

- **Repo:** [`yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers`](https://huggingface.co/yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers)
- **Revision:** `15f1944bf867c08e18dcf0a79e41a6176e590edc`
- **Relationship:** its model card identifies it as the Diffusers version of [`quanhaol/Wan2.2-TI2V-5B-Turbo`](https://huggingface.co/quanhaol/Wan2.2-TI2V-5B-Turbo), based on [`Wan-AI/Wan2.2-TI2V-5B`](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B).
- **Pipeline classes:** `diffusers.WanPipeline` for the first text-to-video beat; `diffusers.WanImageToVideoPipeline` for later beats. Both use the same loaded transformer, VAE, tokenizer and text encoder. The card documents four steps, `guidance_scale=1.0`, `flow_shift=5.0`, 24 fps and 121 frames. The I2V pipeline conditions on the prior clip's final decoded RGB frame held in RAM.
- **Constraints:** the TI2V-5B spatial VAE plus transformer patch size requires width and height in multiples of 32; frame counts follow `4k+1`. The engine rejects invalid values instead of silently resizing or rounding. Benchmark dimensions are 832×480 and 1280×704; both are multiples of 32.
- **Pinned inference environment:** Python 3.12 image, PyTorch 2.8.0, torchvision 0.23.0, Diffusers 0.40.0, Transformers 5.24.1, Hugging Face Hub 1.33.0, tokenizers 0.23.3, and safetensors 0.8.0. Diffusers 0.40 requires Hub `>=1.23,<2`; Transformers 5.24.1 requires Hub `>=1.31,<3`, so Hub 1.33.0 satisfies both. Transformers 5.25+ moves to Hub 2.x, which conflicts with Diffusers 0.40. The model card's examples use BF16 and the two pipeline classes above. The Modal image is pinned, but GPU compatibility still needs the owner's benchmark.

I also checked the three requested candidates. `quanhaol/Wan2.2-TI2V-5B-Turbo` is a real public, distilled repository with its own Wan loader and is not itself a standard Diffusers-format repo. `Wan-AI/Wan2.2-TI2V-5B` is the non-distilled base model. The real `FastVideo/FastWan2.2-TI2V-5B-FullAttn-Diffusers` repo is three-step DMD, but the latest FastVideo source includes a change that rejects image inputs for that FullAttn model; older support-matrix text is stale. I therefore did not use it for a consecutive I2V chain. The selected Diffusers mirror is community-published; compare its generated quality against the original before production use.

## Modal behavior and budget caveats

- The GPU class defaults to `L40S`; use `LENXIQ_WAN_GPU=H100` for a deployment default or `Cls.with_options(gpu="H100")` for the benchmark. `scaledown_window=25`, `max_containers=4`, `timeout=300`, `retries=0`, `volumes={"/models": MODEL_VOL}`, and `enable_memory_snapshot=True` are set. No region is pinned and `non_preemptible` is not enabled.
- CPU Memory Snapshotting is enabled for imports only. GPU memory snapshots remain off: Modal documents them as Alpha, and they were not verified stable with this video pipeline. The model loads after snapshot restore; snapshots do not skip volume weight reads.
- CPU HTTP routes use `@modal.asgi_app()` because `/submit` and `/status` are two routes on one FastAPI app. Modal docs specify `@modal.fastapi_endpoint` for a single endpoint. GPU work uses `@app.cls` / `@modal.method`, `render_chunk.spawn(...)`, and nonblocking `FunctionCall.from_id(...).get(timeout=0)` polling.
- The verified L40S timings are `eco_480p` (832x480) 16.6 GPU seconds per clip (maximum 10 clips per call), `hd_720p` (1280x704) 37.7 GPU seconds per clip (maximum 5 clips per call), and a 27-second cold start. The L40S rate is $0.000553/GPU-second with a 1.25x safety multiplier. The application safe cap is $26.50, the Modal platform cap is $28.00, and Starter compute credit is $30.00. The ledger records reservations and reconciles actual `gpu_seconds` and USD after completion; Modal Starter itself is not an environment-level spend cap.

## Owner setup and commands

### Recommended on Android: manual GitHub Actions workflow

The Android Termux environment is not a supported Modal CLI build target here: its `aarch64-linux-android` Python 3.14 installation attempts to compile Rust-backed `watchfiles`/`cbor2` dependencies without compatible wheels. Use the repository's **`Modal manual operations`** workflow instead. It is `workflow_dispatch`-only and runs on `ubuntu-latest`; it never runs on push, pull request, or schedule.

Add these repository Actions Secrets before dispatching:

- `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` for Modal CLI authentication.
- `LENXIQ_MODAL_AUTH_TOKEN`, the bearer token used by `/submit` and `/status`.
- Optional `HF_TOKEN`; the selected public checkpoint normally downloads without it.

In **Actions → Modal manual operations → Run workflow**, select one action:

1. `setup_secret` creates or replaces the Modal secret. Modal 1.7.1 documents `modal secret create --force SECRET_NAME KEY=VALUE`; `--force` makes reruns idempotent. The workflow disables shell tracing and passes the token as a masked Actions secret, without printing it.
2. `download_weights` runs `modal run modal_worker/download_weights.py`.
3. `deploy` runs `modal deploy modal_worker/wan_engine.py`.
4. `benchmark` runs `modal run modal_worker/benchmark.py` on L40S.
5. `benchmark_h100` runs `modal run modal_worker/benchmark.py --include-h100`.

The `download_weights` action accepts the optional `HF_TOKEN` secret. Copy the benchmark output from the Actions log; no workflow is triggered automatically.

### Desktop CLI alternative

1. **Create an isolated local venv.** Modal Python SDK 1.7.1 supports normal CPython 3.14 (the owner's Python 3.14.10 is suitable; this does not include free-threaded `3.14t`). The remote model image is separately pinned to Python 3.12.

   ```bash
   python3.14 -m venv .venv-modal
   source .venv-modal/bin/activate
   python -m pip install --upgrade pip modal==1.7.1
   modal setup
   ```

2. **Create the authenticated endpoint secret.** Generate a high-entropy token locally, store a copy in the owner’s password manager for the later Studio integration, and create the Modal secret. Do not commit or paste the value into Git.

   ```bash
   export LENXIQ_MODAL_AUTH_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
   modal secret create --force lenxiq-worker-auth LENXIQ_MODAL_AUTH_TOKEN="$LENXIQ_MODAL_AUTH_TOKEN"
   ```

3. **Download and verify the checkpoint into the persistent Modal Volume.** The repo is public; no Hugging Face token is needed. If Hugging Face requires a token for the account, export `HF_TOKEN` in this terminal before running the command; the script forwards it as an ephemeral Modal Secret and never stores it in the Volume.

   ```bash
   modal run modal_worker/download_weights.py
   ```

4. **Deploy the separate authenticated CPU HTTP and GPU app.**

   ```bash
   modal deploy modal_worker/wan_engine.py
   ```

   Save the deployed `/submit` and `/status` URL shown by Modal. Requests use `Authorization: Bearer <LENXIQ_MODAL_AUTH_TOKEN>`.

5. **Run the two-clip dry-run benchmark.** It does not upload to R2. Copy the complete `benchmark app=...` output, including cold-start, per-beat GPU seconds, frame counts, peak VRAM and estimated GPU-only USD.

   ```bash
   modal run modal_worker/benchmark.py
   modal run modal_worker/benchmark.py --include-h100
   ```

6. After confirming the secret is created and the endpoint is deployed, remove the token from this shell when done:

   ```bash
   unset LENXIQ_MODAL_AUTH_TOKEN HF_TOKEN
   ```

The `r2_put_url` is expected to be a short-lived HTTPS presigned PUT URL generated later by the trusted Studio server. Do not expose R2 credentials to the browser or send them to this worker. Completed AI Cinema renders are copied into the separate 1080p master/review flow before `renders/ai-tmp/<video_id>/` is purged. If a render fails before both durable outputs validate, staging remains resumable; `studio_maintenance.py` removes orphaned staging objects after 24 hours while preserving active jobs. Never approve or upload a smoke job: run `python3 studio_ai_cinema_smoke.py --ai-cinema-smoke --live` only as an owner operation, and use the mocked unit test in CI.
