"""Cloudflare R2 custom media & SFX integration with a hard 9.0 GB free-tier cap."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import os
from pathlib import Path
import re
from urllib.parse import quote
import xml.etree.ElementTree as ET

import httpx
from PIL import Image

from studio_media import visual_words

R2_HARD_LIMIT_BYTES = 9_000_000_000
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm"}
SFX_EXTS = {".mp3", ".wav", ".ogg", ".m4a"}


def r2_configured() -> bool:
    return bool(
        os.getenv("R2_ACCOUNT_ID", "").strip()
        and os.getenv("R2_ACCESS_KEY_ID", "").strip()
        and os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    )


def _r2_config() -> tuple[str, str, str, str]:
    account_id = os.getenv("R2_ACCOUNT_ID", "").strip()
    access_key = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    bucket = os.getenv("R2_BUCKET", "lenxiq-custom-assets").strip() or "lenxiq-custom-assets"
    if not (account_id and access_key and secret_key):
        raise ValueError("Cloudflare R2 credentials (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY) are missing.")
    return account_id, access_key, secret_key, bucket


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, date_stamp: str) -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, "auto")
    k_service = _sign(k_region, "s3")
    return _sign(k_service, "aws4_request")


def _signed_headers(method: str, key: str = "", query: dict[str, str] | None = None, payload: bytes = b"") -> tuple[str, dict[str, str]]:
    account_id, access_key, secret_key, bucket = _r2_config()
    host = f"{account_id}.r2.cloudflarestorage.com"
    encoded_key = "/".join(quote(part, safe="-_.~") for part in key.split("/")) if key else ""
    canonical_uri = f"/{bucket}/{encoded_key}" if encoded_key else f"/{bucket}"
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    query_params = query or {}
    canonical_query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query_params.items()))
    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    signed_header_names = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))
    canonical_request = "\n".join([method, canonical_uri, canonical_query, canonical_headers, signed_header_names, payload_hash])

    scope = f"{date_stamp}/auto/s3/aws4_request"
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()])
    signature = hmac.new(_signing_key(secret_key, date_stamp), string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["Authorization"] = f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_header_names}, Signature={signature}"
    url = f"https://{host}{canonical_uri}" + (f"?{canonical_query}" if canonical_query else "")
    return url, headers


def _asset_tags(key: str) -> set[str]:
    stem = Path(key).stem
    stem = re.sub(r"^[a-f0-9]{8}-", "", stem, flags=re.I)
    return set(visual_words(stem.replace("-", " ").replace("_", " "))) | {
        part.lower() for part in re.split(r"[-_\s]+", stem) if len(part) >= 2
    }


def list_r2_assets(catalog: dict | None = None) -> dict[str, list[dict]]:
    """Return cached R2 asset inventory grouped into images, videos, and sfx."""
    if catalog is not None and "r2_inventory" in catalog:
        return catalog["r2_inventory"]
    if not r2_configured():
        inventory = {"image": [], "video": [], "sfx": []}
        if catalog is not None:
            catalog["r2_inventory"] = inventory
        return inventory

    inventory: dict[str, list[dict]] = {"image": [], "video": [], "sfx": []}
    total_bytes = 0
    continuation = None
    with httpx.Client(timeout=30) as client:
        for _ in range(50):
            query = {"list-type": "2", "max-keys": "1000"}
            if continuation:
                query["continuation-token"] = continuation
            url, headers = _signed_headers("GET", "", query)
            response = client.get(url, headers=headers)
            response.raise_for_status()
            root = ET.fromstring(response.text)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag.split("}", 1)[0] + "}"
            for node in root.findall(f"{ns}Contents"):
                key = node.findtext(f"{ns}Key") or ""
                size = int(node.findtext(f"{ns}Size") or "0")
                total_bytes += size
                ext = Path(key).suffix.lower()
                item = {"key": key, "size": size, "tags": _asset_tags(key), "ext": ext}
                if key.startswith("images/") and ext in IMAGE_EXTS:
                    inventory["image"].append(item)
                elif key.startswith("clips/") and ext in VIDEO_EXTS:
                    inventory["video"].append(item)
                elif key.startswith("sfx/") and ext in SFX_EXTS:
                    inventory["sfx"].append(item)
            truncated = root.findtext(f"{ns}IsTruncated") == "true"
            continuation = root.findtext(f"{ns}NextContinuationToken")
            if not truncated or not continuation:
                break

    if total_bytes > R2_HARD_LIMIT_BYTES:
        print(f"[r2] WARNING: R2 bucket usage ({total_bytes / 1e9:.2f} GB) exceeds 9.0 GB safety cap.", flush=True)
    if catalog is not None:
        catalog["r2_inventory"] = inventory
    return inventory


def download_r2_object(key: str, dest: Path) -> Path:
    url, headers = _signed_headers("GET", key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=90, follow_redirects=True) as client:
        with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            with dest.open("wb") as out:
                for chunk in response.iter_bytes(chunk_size=131072):
                    if chunk:
                        out.write(chunk)
    return dest


def _score_asset(asset: dict, query_words: set[str], pinned: set[str]) -> tuple[int, int]:
    overlap = len(asset["tags"] & query_words)
    is_pinned = 1 if asset["key"] in pinned else 0
    return (is_pinned, overlap)


def fetch_custom_r2_broll(scene: dict, target: Path, used: set[str], catalog: dict) -> tuple[Path, str] | None:
    """Select and download a custom image or short video clip from Cloudflare R2."""
    custom = scene.get("custom_media") or {}
    if not custom.get("enabled") or not r2_configured():
        return None
    inventory = list_r2_assets(catalog)
    pinned = set(custom.get("asset_keys") or [])
    candidates = [*inventory["video"], *inventory["image"]]
    if pinned:
        pinned_only = [item for item in candidates if item["key"] in pinned]
        if pinned_only:
            candidates = pinned_only
    if not candidates:
        return None

    query_text = " ".join([*(scene.get("search_queries") or []), scene.get("spoken") or "", scene.get("narration") or ""])
    query_words = set(visual_words(query_text))
    unused = [item for item in candidates if f"r2:{item['key']}" not in used]
    pool = unused or candidates

    prefer_image = int(scene.get("scene_number", 1)) % 2 == 0
    best = max(
        pool,
        key=lambda item: (
            *_score_asset(item, query_words, pinned),
            1 if (item["ext"] in IMAGE_EXTS) == prefer_image else 0,
        ),
    )

    clip_id = f"r2:{best['key']}"
    if best["ext"] in IMAGE_EXTS:
        raw_img = target.with_name(f"{target.stem}_r2{best['ext']}")
        download_r2_object(best["key"], raw_img)
        out_png = target.with_suffix(".png")
        with Image.open(raw_img) as img:
            img.convert("RGB").save(out_png, format="PNG")
        if raw_img != out_png:
            raw_img.unlink(missing_ok=True)
        used.add(clip_id)
        return out_png, clip_id

    raw_vid = target.with_suffix(best["ext"])
    download_r2_object(best["key"], raw_vid)
    if raw_vid != target:
        raw_vid.replace(target)
    used.add(clip_id)
    return target, clip_id


def fetch_custom_r2_sfx(scene: dict, directory: Path, catalog: dict, index: int) -> Path | None:
    """Pick and download a matching sound effect from R2 sfx/ for scene transitions."""
    custom = scene.get("custom_media") or {}
    if not custom.get("enabled") or custom.get("include_sfx", True) is False or not r2_configured():
        return None
    inventory = list_r2_assets(catalog)
    sfx_pool = inventory.get("sfx") or []
    if not sfx_pool:
        return None
    query_words = set(visual_words(" ".join([scene.get("narration") or "", *(scene.get("search_queries") or [])])))
    scored = sorted(sfx_pool, key=lambda item: len(item["tags"] & query_words), reverse=True)
    chosen = scored[0] if len(scored[0]["tags"] & query_words) > 0 else sfx_pool[index % len(sfx_pool)]
    dest = directory / f"sfx_{index:02d}{chosen['ext']}"
    if not dest.is_file():
        download_r2_object(chosen["key"], dest)
    return dest
