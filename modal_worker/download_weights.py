"""Download pinned Wan 2.2 and/or MuseTalk v1.5 weights into persistent Modal Volumes.

Run with:
  - ``modal run modal_worker/download_weights.py`` (Wan 2.2)
  - ``modal run modal_worker/download_weights.py --target musetalk`` (MuseTalk v1.5)
  - ``modal run modal_worker/download_weights.py --target all``

HF_TOKEN is optional: these public repositories can be downloaded anonymously.
"""

from __future__ import annotations

import json
import os
import shutil
import tarfile
from pathlib import Path

import modal

APP_NAME = "lenxiq-wan22-weights"
VOLUME_NAME = "lenxiq-wan22-weights"
MODEL_DIR = Path("/models/wan22-ti2v-5b-turbo")
HF_REPO_ID = "yetter-ai/Wan2.2-TI2V-5B-Turbo-Diffusers"
HF_REVISION = "15f1944bf867c08e18dcf0a79e41a6176e590edc"

KEYFRAME_MODEL_DIR = Path("/models/realvisxl-v5-lightning")
KEYFRAME_HF_REPO = "SG161222/RealVisXL_V5.0_Lightning"
KEYFRAME_REQUIRED_FILES = (
    "model_index.json",
    "scheduler/scheduler_config.json",
    "tokenizer/vocab.json",
    "tokenizer_2/vocab.json",
    "text_encoder/config.json",
    "text_encoder/model.fp16.safetensors",
    "text_encoder_2/config.json",
    "text_encoder_2/model.fp16.safetensors",
    "unet/config.json",
    "unet/diffusion_pytorch_model.fp16.safetensors",
    "vae/config.json",
    "vae/diffusion_pytorch_model.safetensors",
)

MUSETALK_VOLUME_NAME = "lenxiq-musetalk-weights"
MUSETALK_MODELS_ROOT = Path("/musetalk-models")
MUSETALK_HF_REPO = "TMElyralab/MuseTalk"
MUSETALK_VAE_REPO = "stabilityai/sd-vae-ft-mse"
MUSETALK_WHISPER_REPO = "openai/whisper-tiny"
MUSETALK_CODE_ARCHIVE_URL = "https://github.com/TMElyralab/MuseTalk/archive/refs/heads/main.tar.gz"
GFPGAN_V14_URL = "https://github.com/TencentARC/GFPGAN/releases/download/v1.3.4/GFPGANv1.4.pth"
GFPGAN_V14_MIN_BYTES = 300_000_000

DITTO_VOLUME_NAME = "lenxiq-ditto-weights"
DITTO_MODELS_ROOT = Path("/ditto-models")
DITTO_HF_REPO = "digital-avatar/ditto-talkinghead"
DITTO_CODE_ARCHIVE_URL = "https://github.com/antgroup/ditto-talkinghead/archive/refs/heads/main.tar.gz"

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
musetalk_volume = modal.Volume.from_name(MUSETALK_VOLUME_NAME, create_if_missing=True)
ditto_volume = modal.Volume.from_name(DITTO_VOLUME_NAME, create_if_missing=True)

# A missing HF_TOKEN is omitted. The public, pinned repositories need no token.
hf_secret = modal.Secret.from_dict({"HF_TOKEN": os.environ.get("HF_TOKEN") or None})

download_image = modal.Image.debian_slim(python_version="3.12").pip_install(
    "huggingface_hub==0.36.0",
    "httpx==0.28.1",
)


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


@app.function(
    image=download_image,
    volumes={str(MUSETALK_MODELS_ROOT): musetalk_volume},
    secrets=[hf_secret],
    timeout=2 * 60 * 60,
    retries=0,
)
def download_musetalk_weights() -> dict[str, object]:
    """Pre-cache all MuseTalk v1.5 weights (UNet, SD-VAE, Whisper, DWPose, BiSeNet, repo code)."""
    import httpx
    from huggingface_hub import snapshot_download

    musetalk_volume.reload()
    MUSETALK_MODELS_ROOT.mkdir(parents=True, exist_ok=True)
    musetalk_dir = MUSETALK_MODELS_ROOT / "musetalk"
    vae_dir = MUSETALK_MODELS_ROOT / "sd-vae-ft-mse"
    whisper_dir = MUSETALK_MODELS_ROOT / "whisper-tiny"
    gfpgan_dir = MUSETALK_MODELS_ROOT / "gfpgan"
    gfpgan_file = gfpgan_dir / "GFPGANv1.4.pth"
    repo_dir = MUSETALK_MODELS_ROOT / "repo"
    token = os.environ.get("HF_TOKEN") or None

    print("[musetalk-weights] Downloading TMElyralab/MuseTalk (v1.5 UNet + dwpose + face-parse-bisent)...", flush=True)
    snapshot_download(
        repo_id=MUSETALK_HF_REPO,
        local_dir=str(musetalk_dir),
        allow_patterns=[
            "musetalkV15/*",
            "dwpose/*",
            "face-parse-bisent/*",
        ],
        token=token,
    )

    print("[musetalk-weights] Downloading stabilityai/sd-vae-ft-mse...", flush=True)
    snapshot_download(
        repo_id=MUSETALK_VAE_REPO,
        local_dir=str(vae_dir),
        allow_patterns=[
            "config.json",
            "diffusion_pytorch_model.safetensors",
            "diffusion_pytorch_model.bin",
        ],
        token=token,
    )

    print("[musetalk-weights] Downloading openai/whisper-tiny...", flush=True)
    snapshot_download(
        repo_id=MUSETALK_WHISPER_REPO,
        local_dir=str(whisper_dir),
        allow_patterns=[
            "config.json",
            "model.safetensors",
            "pytorch_model.bin",
            "preprocessor_config.json",
            "tokenizer_config.json",
            "vocab.json",
            "merges.txt",
        ],
        token=token,
    )

    print("[musetalk-weights] Downloading TMElyralab/MuseTalk source archive...", flush=True)
    archive_path = MUSETALK_MODELS_ROOT / "musetalk-repo.tar.gz"
    with httpx.stream("GET", MUSETALK_CODE_ARCHIVE_URL, timeout=180.0, follow_redirects=True) as resp:
        resp.raise_for_status()
        with archive_path.open("wb") as fh:
            for chunk in resp.iter_bytes(65536):
                fh.write(chunk)
    extract_dir = MUSETALK_MODELS_ROOT / "_extract"
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as tar:
        members = tar.getmembers()
        top_prefix = members[0].name.split("/")[0] if members else "MuseTalk-main"
        tar.extractall(path=extract_dir, filter="data")
    extracted_root = extract_dir / top_prefix
    if (extracted_root / "musetalk").is_dir():
        if repo_dir.exists():
            shutil.rmtree(repo_dir, ignore_errors=True)
        extracted_root.rename(repo_dir)
    shutil.rmtree(extract_dir, ignore_errors=True)
    archive_path.unlink(missing_ok=True)

    gfpgan_dir.mkdir(parents=True, exist_ok=True)
    if not (gfpgan_file.is_file() and gfpgan_file.stat().st_size >= GFPGAN_V14_MIN_BYTES):
        print("[musetalk-weights] Downloading GFPGANv1.4.pth face restoration checkpoint...", flush=True)
        tmp_gfpgan = gfpgan_file.with_suffix(".pth.download")
        with httpx.stream("GET", GFPGAN_V14_URL, timeout=300.0, follow_redirects=True) as resp:
            resp.raise_for_status()
            with tmp_gfpgan.open("wb") as fh:
                for chunk in resp.iter_bytes(131072):
                    fh.write(chunk)
        if tmp_gfpgan.stat().st_size < GFPGAN_V14_MIN_BYTES:
            tmp_gfpgan.unlink(missing_ok=True)
            raise RuntimeError("Downloaded GFPGANv1.4.pth is truncated.")
        tmp_gfpgan.replace(gfpgan_file)

    unet_file = musetalk_dir / "musetalkV15" / "unet.pth"
    cfg_file = musetalk_dir / "musetalkV15" / "musetalk.json"
    required = [
        unet_file,
        cfg_file,
        vae_dir / "config.json",
        whisper_dir / "config.json",
        whisper_dir / "preprocessor_config.json",
        repo_dir / "musetalk",
        gfpgan_file,
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise RuntimeError("MuseTalk v1.5 + GFPGAN volume snapshot incomplete: " + ", ".join(missing))

    marker = MUSETALK_MODELS_ROOT / ".lenxiq-musetalk-v15.json"
    marker.write_text(
        json.dumps({
            "version": "1.5+gfpgan1.4",
            "musetalk_repo": MUSETALK_HF_REPO,
            "vae_repo": MUSETALK_VAE_REPO,
            "whisper_repo": MUSETALK_WHISPER_REPO,
            "unet_bytes": unet_file.stat().st_size,
            "gfpgan_bytes": gfpgan_file.stat().st_size,
            "has_dwpose": (musetalk_dir / "dwpose").is_dir(),
            "has_face_parse": (musetalk_dir / "face-parse-bisent").is_dir(),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    musetalk_volume.commit()
    return {
        "volume": MUSETALK_VOLUME_NAME,
        "unet_bytes": unet_file.stat().st_size,
        "gfpgan_bytes": gfpgan_file.stat().st_size,
        "has_dwpose": (musetalk_dir / "dwpose").is_dir(),
        "has_face_parse": (musetalk_dir / "face-parse-bisent").is_dir(),
        "has_repo": (repo_dir / "musetalk").is_dir(),
    }


@app.function(
    image=download_image,
    volumes={str(DITTO_MODELS_ROOT): ditto_volume},
    secrets=[hf_secret],
    timeout=2 * 60 * 60,
    retries=0,
)
def download_ditto_weights() -> dict[str, object]:
    """Pre-cache antgroup/ditto-talkinghead code & PyTorch checkpoints onto lenxiq-ditto-weights."""
    import httpx
    from huggingface_hub import snapshot_download

    ditto_volume.reload()
    DITTO_MODELS_ROOT.mkdir(parents=True, exist_ok=True)
    ckpt_dir = DITTO_MODELS_ROOT / "checkpoints"
    repo_dir = DITTO_MODELS_ROOT / "repo"
    token = os.environ.get("HF_TOKEN") or None

    print("[ditto-weights] Downloading digital-avatar/ditto-talkinghead (ditto_cfg + ditto_pytorch)...", flush=True)
    snapshot_download(
        repo_id=DITTO_HF_REPO,
        local_dir=str(ckpt_dir),
        allow_patterns=[
            "ditto_cfg/v0.4_hubert_cfg_pytorch.pkl",
            "ditto_pytorch/models/*",
            "ditto_pytorch/aux_models/*",
        ],
        token=token,
    )

    print("[ditto-weights] Downloading antgroup/ditto-talkinghead source archive...", flush=True)
    archive_path = DITTO_MODELS_ROOT / "ditto-repo.tar.gz"
    with httpx.stream("GET", DITTO_CODE_ARCHIVE_URL, timeout=180.0, follow_redirects=True) as resp:
        resp.raise_for_status()
        with archive_path.open("wb") as fh:
            for chunk in resp.iter_bytes(65536):
                fh.write(chunk)
    extract_dir = DITTO_MODELS_ROOT / "_extract"
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as tar:
        members = tar.getmembers()
        top_prefix = members[0].name.split("/")[0] if members else "ditto-talkinghead-main"
        tar.extractall(path=extract_dir, filter="data")
    extracted_root = extract_dir / top_prefix
    if (extracted_root / "stream_pipeline_offline.py").is_file():
        if repo_dir.exists():
            shutil.rmtree(repo_dir, ignore_errors=True)
        extracted_root.rename(repo_dir)
    shutil.rmtree(extract_dir, ignore_errors=True)
    archive_path.unlink(missing_ok=True)

    required = [
        ckpt_dir / "ditto_cfg" / "v0.4_hubert_cfg_pytorch.pkl",
        ckpt_dir / "ditto_pytorch" / "models" / "appearance_extractor.pth",
        ckpt_dir / "ditto_pytorch" / "models" / "motion_extractor.pth",
        ckpt_dir / "ditto_pytorch" / "models" / "lmdm_v0.4_hubert.pth",
        ckpt_dir / "ditto_pytorch" / "models" / "stitch_network.pth",
        ckpt_dir / "ditto_pytorch" / "models" / "warp_network.pth",
        ckpt_dir / "ditto_pytorch" / "models" / "decoder.pth",
        ckpt_dir / "ditto_pytorch" / "aux_models" / "hubert_streaming_fix_kv.onnx",
        ckpt_dir / "ditto_pytorch" / "aux_models" / "det_10g.onnx",
        ckpt_dir / "ditto_pytorch" / "aux_models" / "face_landmarker.task",
        repo_dir / "stream_pipeline_offline.py",
    ]
    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError("Ditto TalkingHead volume snapshot incomplete: " + ", ".join(missing))

    total_bytes = sum(p.stat().st_size for p in required if p.is_file())
    marker = DITTO_MODELS_ROOT / ".lenxiq-ditto-pytorch.json"
    marker.write_text(
        json.dumps({
            "version": "v0.4-pytorch",
            "hf_repo": DITTO_HF_REPO,
            "verified_bytes": total_bytes,
            "files": len(required),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    ditto_volume.commit()
    return {
        "volume": DITTO_VOLUME_NAME,
        "verified_bytes": total_bytes,
        "files": len(required),
    }


@app.function(
    image=download_image,
    volumes={"/models": model_volume},
    secrets=[hf_secret],
    timeout=2 * 60 * 60,
    retries=0,
)
def download_keyframe_weights() -> dict[str, object]:
    """Pre-cache compact fp16 RealVisXL V5.0 Lightning + fp32 VAE (~6.5 GB) onto lenxiq-wan22-weights."""
    from huggingface_hub import snapshot_download

    model_volume.reload()
    KEYFRAME_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("HF_TOKEN") or None
    snapshot_download(
        repo_id=KEYFRAME_HF_REPO,
        local_dir=str(KEYFRAME_MODEL_DIR),
        token=token,
        allow_patterns=[
            "model_index.json",
            "scheduler/*",
            "tokenizer/*",
            "tokenizer_2/*",
            "text_encoder/config.json",
            "text_encoder/model.fp16.safetensors",
            "text_encoder_2/config.json",
            "text_encoder_2/model.fp16.safetensors",
            "unet/config.json",
            "unet/diffusion_pytorch_model.fp16.safetensors",
            "vae/config.json",
            "vae/diffusion_pytorch_model.safetensors",
        ],
    )
    missing = [rel for rel in KEYFRAME_REQUIRED_FILES if not (KEYFRAME_MODEL_DIR / rel).is_file()]
    if missing:
        raise RuntimeError("RealVisXL keyframe snapshot is incomplete: " + ", ".join(missing))
    total_bytes = sum((KEYFRAME_MODEL_DIR / rel).stat().st_size for rel in KEYFRAME_REQUIRED_FILES)
    marker = KEYFRAME_MODEL_DIR / ".lenxiq-keyframe.json"
    marker.write_text(
        json.dumps({
            "repo_id": KEYFRAME_HF_REPO,
            "verified_bytes": total_bytes,
            "required_files": len(KEYFRAME_REQUIRED_FILES),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    model_volume.commit()
    return {
        "repo_id": KEYFRAME_HF_REPO,
        "model_dir": str(KEYFRAME_MODEL_DIR),
        "required_files": len(KEYFRAME_REQUIRED_FILES),
        "verified_bytes": total_bytes,
    }


@app.local_entrypoint()
def main(target: str = "wan") -> None:
    choice = (target or "wan").strip().lower()
    if choice in {"wan", "all"}:
        result = download_weights.remote()
        print(
            "Verified pinned Wan checkpoint in Modal Volume: "
            f"{result['repo_id']}@{result['revision']} "
            f"({result['verified_bytes']} bytes across {result['required_files']} required files)."
        )
    if choice in {"keyframe", "all"}:
        kf = download_keyframe_weights.remote()
        print(
            "Verified RealVisXL keyframe checkpoint in Modal Volume: "
            f"{kf['repo_id']} ({kf['verified_bytes']} bytes across {kf['required_files']} required files)."
        )
    if choice in {"musetalk", "all"}:
        mt = download_musetalk_weights.remote()
        print(
            "Verified MuseTalk v1.5 + GFPGAN v1.4 weights in Modal Volume "
            f"{mt['volume']}: unet={mt['unet_bytes']} bytes, gfpgan={mt['gfpgan_bytes']} bytes, "
            f"dwpose={mt['has_dwpose']}, face_parse={mt['has_face_parse']}, repo={mt['has_repo']}."
        )
    if choice in {"ditto", "all"}:
        dt = download_ditto_weights.remote()
        print(
            "Verified Ditto TalkingHead PyTorch weights in Modal Volume "
            f"{dt['volume']}: {dt['verified_bytes']} bytes across {dt['files']} required files."
        )
