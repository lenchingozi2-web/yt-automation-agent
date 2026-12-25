"""Owner-run, no-upload two-beat Wan benchmark.

Run: ``modal run modal_worker/benchmark.py``
Optional H100 comparison: ``modal run modal_worker/benchmark.py --include-h100``
"""

from __future__ import annotations

import time

import modal

from modal_worker.wan_engine import APP_NAME, Wan22Engine, app

# Current Modal public GPU-only list prices observed 2026-12-25. The measured
# runtime values, not these published rates, are what Phase 2 must calibrate.
GPU_RATE_USD_PER_SEC = {"L40S": 0.000553, "H100": 0.001192}

BENCHMARK_JOBS = [
    {
        "beat_id": "benchmark-eco-480p",
        "prompt": "A cinematic aerial glide over a quiet green coastline at sunrise, soft sea mist, natural light, documentary realism.",
        "width": 832,
        "height": 480,
        "frames": 121,
        "fps": 24,
        "seed": 22120,
        "dry_run": True,
    },
    {
        "beat_id": "benchmark-hd-720p",
        "prompt": "The same coastline from a closer shore-level view; small waves move over dark stones as the sun clears the horizon, documentary realism.",
        "width": 1280,
        "height": 704,
        "frames": 121,
        "fps": 24,
        "seed": 22121,
        "dry_run": True,
    },
]


@app.local_entrypoint()
def main(include_h100: bool = False) -> None:
    gpu_types = ["L40S"] + (["H100"] if include_h100 else [])
    for gpu_type in gpu_types:
        worker_class = Wan22Engine.with_options(gpu=gpu_type)
        worker = worker_class()
        started = time.perf_counter()
        results = worker.render_chunk.remote(BENCHMARK_JOBS)
        wall_seconds = time.perf_counter() - started

        failures = [item for item in results if item.get("status") == "failed"]
        if failures:
            for item in failures:
                print(f"ERROR gpu={gpu_type} beat_id={item['beat_id']} error={item['error']}")
            raise RuntimeError(f"Wan benchmark failed on {gpu_type}.")

        gpu_seconds = sum(float(item["gpu_seconds"]) for item in results)
        cold_start_seconds = max(0.0, wall_seconds - gpu_seconds)
        peak_vram_gb = max(float(item.get("peak_vram_gb") or 0.0) for item in results)
        frames = ",".join(str(int(item["frames"])) for item in results)
        total_frames = sum(int(item["frames"]) for item in results)
        estimated_usd = gpu_seconds * GPU_RATE_USD_PER_SEC[gpu_type]
        print(
            f"benchmark app={APP_NAME} gpu={gpu_type} "
            f"cold_start_seconds={cold_start_seconds:.3f} "
            f"gpu_seconds={gpu_seconds:.3f} frames={frames} total_frames={total_frames} "
            f"peak_vram_gb={peak_vram_gb:.3f} estimated_usd={estimated_usd:.6f} "
            f"wall_seconds={wall_seconds:.3f}"
        )
        for item in results:
            print(
                f"  beat_id={item['beat_id']} status={item['status']} "
                f"dimensions={item['width']}x{item['height']} frames={item['frames']} "
                f"gpu_seconds={item['gpu_seconds']:.3f} "
                f"peak_vram_gb={item.get('peak_vram_gb', 0.0):.3f}"
            )
    print("Cost is GPU-list-price-only; Modal bills CPU and memory separately.")
