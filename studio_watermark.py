"""Shared LenxiQ brand watermark asset builder and FFmpeg compositing helper.

Every Studio production mode (Auto Video, AI Cinema, Custom Video, Podcast Studio)
uses this single module so every rendered Review Copy and Master carries the same
clean, unobtrusive LenxiQ corner watermark derived from ``brand/wordmark.webp``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent
SOURCE_WORDMARK = ROOT / "brand" / "wordmark.webp"
WATERMARK_PATH = ROOT / "brand" / "watermark.png"
WATERMARK_VERSION = "lenxiq-wm-v1"


def build_watermark_asset(
    source: Path = SOURCE_WORDMARK,
    target: Path = WATERMARK_PATH,
    *,
    foreground_opacity: float = 0.78,
    shadow_opacity: float = 0.44,
) -> Path:
    """Derive a crisp transparent PNG watermark from the repository's LenxiQ wordmark."""
    if not source.is_file():
        raise FileNotFoundError(f"LenxiQ logo source asset is missing: {source}")

    with Image.open(source) as raw:
        rgb = np.asarray(raw.convert("RGB"), dtype=np.float32)

    # Sample background color from the four corners of the clean navy plate.
    corners = np.stack([rgb[0, 0], rgb[0, -1], rgb[-1, 0], rgb[-1, -1]], axis=0)
    bg = np.median(corners, axis=0)

    # Color distance from the navy background cleanly separates both white and
    # golden-yellow foreground shapes while keeping smooth anti-aliased edges.
    diff = rgb - bg[None, None, :]
    dist = np.linalg.norm(diff, axis=2)

    # Normalize alpha smoothly across the anti-aliased transition band.
    low, high = 26.0, 185.0
    alpha = np.clip((dist - low) / (high - low), 0.0, 1.0)
    # Soft gamma makes fine typography strokes crisp without harsh jaggedness.
    alpha = np.power(alpha, 0.85)

    # Un-premultiply against the navy backdrop to eliminate any dark fringing.
    safe_a = np.maximum(alpha, 0.08)[..., None]
    fg_rgb = np.clip((rgb - (1.0 - alpha[..., None]) * bg[None, None, :]) / safe_a, 0.0, 255.0)

    fg_rgba = np.zeros((*rgb.shape[:2], 4), dtype=np.uint8)
    fg_rgba[..., :3] = np.rint(fg_rgb).astype(np.uint8)
    fg_rgba[..., 3] = np.rint(alpha * 255.0).astype(np.uint8)

    foreground = Image.fromarray(fg_rgba, mode="RGBA")
    bbox = foreground.getbbox()
    if bbox is not None:
        foreground = foreground.crop(bbox)

    # Add clean transparent margin for a soft contrast drop shadow.
    pad = 14
    canvas_w = foreground.width + pad * 2
    canvas_h = foreground.height + pad * 2

    # Build a soft dark shadow from the foreground silhouette so the watermark
    # remains legible over both bright highlights and dark cinematic frames.
    alpha_mask = foreground.getchannel("A")
    shadow_alpha = alpha_mask.point(lambda v: int(round(v * shadow_opacity)))
    shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    shadow_stamp = Image.new("RGBA", foreground.size, (6, 12, 20, 255))
    shadow_stamp.putalpha(shadow_alpha)
    shadow_layer.paste(shadow_stamp, (pad, pad + 3), shadow_stamp)
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=4.5))

    # Apply subtle broadcast semi-transparency to the crisp foreground logo.
    logo_alpha = alpha_mask.point(lambda v: int(round(v * foreground_opacity)))
    logo_layer = foreground.copy()
    logo_layer.putalpha(logo_alpha)

    composed = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    composed.alpha_composite(shadow_layer)
    composed.alpha_composite(logo_layer, (pad, pad))

    target.parent.mkdir(parents=True, exist_ok=True)
    composed.save(target, format="PNG", optimize=True)
    return target


def resolve_watermark_asset() -> Path:
    """Return the validated transparent PNG watermark asset, regenerating if absent."""
    if WATERMARK_PATH.is_file() and WATERMARK_PATH.stat().st_size > 256:
        return WATERMARK_PATH
    return build_watermark_asset(SOURCE_WORDMARK, WATERMARK_PATH)


def watermark_geometry(width: int, height: int) -> dict[str, Any]:
    """Compute proportional top-right size and safe padding for 16:9 and 9:16 video.

    Top-right placement stays completely clear of:
    - bottom burned-in captions (MarginV=100 landscape / 300 portrait),
    - Podcast lower-third title bar and bottom-right PiP avatars,
    - YouTube desktop scrubber bar and YouTube Shorts lower-right action buttons.
    """
    portrait = height > width
    if portrait:
        target_w = max(56, int(round(width * 0.19)) // 2 * 2)
        pad_x = max(18, int(round(width * 0.042)))
        pad_y = max(22, int(round(height * 0.045)))
    else:
        target_w = max(64, int(round(width * 0.105)) // 2 * 2)
        pad_x = max(18, int(round(width * 0.028)))
        pad_y = max(18, int(round(height * 0.032)))
    return {
        "width": target_w,
        "pad_x": pad_x,
        "pad_y": pad_y,
        "corner": "top_right",
        "x_expr": f"W-w-{pad_x}",
        "y_expr": str(pad_y),
    }


def watermark_overlay_filter(
    base_label: str,
    wm_input_index: int,
    width: int,
    height: int,
    *,
    output_label: str = "[wmout]",
) -> tuple[list[str], str]:
    """Return FFmpeg filtergraph steps and final label applying the global watermark."""
    geom = watermark_geometry(width, height)
    scaled_label = f"[wm_{wm_input_index}]"
    steps = [
        f"[{wm_input_index}:v]scale={geom['width']}:-1:flags=lanczos,format=rgba{scaled_label}",
        f"{base_label}{scaled_label}overlay={geom['x_expr']}:{geom['y_expr']}:format=auto{output_label}",
    ]
    return steps, output_label


if __name__ == "__main__":
    path = build_watermark_asset()
    with Image.open(path) as img:
        print(f"Generated {path} ({img.size[0]}x{img.size[1]}, mode={img.mode}, bytes={path.stat().st_size})")
