"""Unit tests for optional SFX mixing helper in worker.py."""
from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from typing import Callable


def _load_mix_scene_sfx(run_fn: Callable[[list[str]], object]):
    try:
        import worker  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        source = (Path(__file__).resolve().parent.parent / "worker.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "mix_scene_sfx")
        mod = ast.Module(body=[func], type_ignores=[])
        ns = {"Path": Path, "run": run_fn}
        exec(compile(mod, "worker.py", "exec"), ns)
        return ns["mix_scene_sfx"], None
    return worker.mix_scene_sfx, worker


class TestWorkerSfxMixing(unittest.TestCase):
    def test_noop_when_sfx_none_or_missing(self):
        calls: list[list[str]] = []
        fn, mod = _load_mix_scene_sfx(calls.append)
        with tempfile.TemporaryDirectory() as tmp:
            pcm = Path(tmp) / "scene.wav"
            pcm.write_bytes(b"RIFF")
            missing = Path(tmp) / "missing.wav"
            if mod is not None:
                from unittest.mock import patch
                with patch.object(mod, "run", side_effect=calls.append):
                    self.assertEqual(fn(pcm, None, 5.0), pcm)
                    self.assertEqual(fn(pcm, missing, 5.0), pcm)
            else:
                self.assertEqual(fn(pcm, None, 5.0), pcm)
                self.assertEqual(fn(pcm, missing, 5.0), pcm)
            self.assertEqual(calls, [])

    def test_invokes_ffmpeg_when_sfx_present(self):
        calls: list[list[str]] = []

        def fake_run(cmd: list[str]):
            calls.append(cmd)
            Path(cmd[-1]).write_bytes(b"MIXED")

        fn, mod = _load_mix_scene_sfx(fake_run)
        with tempfile.TemporaryDirectory() as tmp:
            pcm = Path(tmp) / "scene.wav"
            sfx = Path(tmp) / "whoosh.wav"
            pcm.write_bytes(b"PCM")
            sfx.write_bytes(b"SFX")
            if mod is not None:
                from unittest.mock import patch
                with patch.object(mod, "run", side_effect=fake_run):
                    out = fn(pcm, sfx, 5.0, volume=0.25)
            else:
                out = fn(pcm, sfx, 5.0, volume=0.25)
            self.assertEqual(out, pcm)
            self.assertEqual(pcm.read_bytes(), b"MIXED")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "ffmpeg")
            self.assertIn("amix=inputs=2:duration=first:normalize=0", " ".join(calls[0]))


if __name__ == "__main__":
    unittest.main()
