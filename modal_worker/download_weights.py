"""Download the public distilled Wan checkpoint into a persistent Modal Volume.

Run with ``modal run modal_worker/download_weights.py``. HF_TOKEN is optional:
this public repository can be downloaded anonymously. If HF_TOKEN is present in
this local process, it is forwarded to the isolated Modal Function as a Modal
Secret and is never written to the Volume.
"""

from __future__ import annotations

import os
from pathlib import Path

import modal

APP_NAME = "lenxiq-wan22-weights"
VOLUME_NAME = "lenxiq-wan22-weights"
MODEL_DIR = Path("/models/wan22-ti2v-5b-turbo")
HF_REPO_ID = "yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers"
HF_REVISION = "15f1944bf867c08e18dcf0a79e41a6176e590edc"

REQUIRED_FILES = (
    "model_index.json",
    "scheduler/scheduler_config.json",
    "text_encoder/config.json",
    "text_encoder/model.safetensors.index.json",
    "tokenizer/tokenizer.json",
    "transformer/config.json",
    "transformer/diffusion_pytorch_model.safetensors.index.json",
    "vae/config.json",
    "vae/diffusion_pytorch_model.safetensors",
)

app = modal.App(APP_NAME)
model_volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)

# A missing HF_TOKEN is omitted. The public, pinned repository needs no token.
hf_secret = modal.Secret.from_dict({"HF_TOKEN": os.environ.get("HF_TOKEN") or None})

download_image = modal.Image.debian_slim(python_version="3.12").pip_install("huggingface_hub==0.36.0")


@app.function(
    image=download_image,
    volumes={"/models": model_volume},
    secrets=[hf_secret],
    timeout=4 * 60 * 60,
    retries=0,
)
def download_weights() -> dict[str, object]:
    from huggingface_hub import snapshot_download

    model_volume.reload()
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("HF_TOKEN") or None
    snapshot_download(
        repo_id=HF_REPO_ID,
        revision=HF_REVISION,
        local_dir=str(MODEL_DIR),
        token=token,
    )

    missing = [relative for relative in REQUIRED_FILES if not (MODEL_DIR / relative).is_file()]
    if missing:
        raise RuntimeError("Hugging Face snapshot is incomplete: " + ", ".join(missing))

    # The marker lets the GPU container reject a partially downloaded Volume
    # before trying to initialize a 5B-parameter model.
    marker = MODEL_DIR / ".lenxiq-weights.json"
    marker.write_text(
        '{"repo_id":"' + HF_REPO_ID + '","revision":"' + HF_REVISION + '"}\n',
        encoding="utf-8",
    )
    total_bytes = sum((MODEL_DIR / relative).stat().st_size for relative in REQUIRED_FILES)
    model_volume.commit()
    return {
        "repo_id": HF_REPO_ID,
        "revision": HF_REVISION,
        "model_dir": str(MODEL_DIR),
        "required_files": len(REQUIRED_FILES),
        "verified_bytes": total_bytes,
    }


@app.local_entrypoint()
def main() -> None:
    result = download_weights.remote()
    print(
        "Verified pinned Wan checkpoint in Modal Volume: "
        f"{result['repo_id']}@{result['revision']} "
        f"({result['verified_bytes']} bytes across {result['required_files']} required files)."
    )
