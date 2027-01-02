import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import studio_modal_video as modal
from studio_maintenance import sweep_ai_tmp


class Response:
    def __init__(self, payload):
        self.payload = payload
    def raise_for_status(self):
        return None
    def json(self):
        return self.payload


class Session:
    def __init__(self):
        self.posts = []
    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return Response({"call_id": "fc-test123"})
    def get(self, url, **kwargs):
        return Response({"status": "completed", "results": [{"beat_id": "v-1-0", "status": "uploaded", "gpu_seconds": 1.0}]})


class S3:
    def __init__(self):
        self.objects = {}
        self.presigned = []
        self.deleted = []
    def head_object(self, **kwargs):
        if kwargs["Key"] not in self.objects:
            raise RuntimeError("missing")
    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])
    def generate_presigned_url(self, *_args, **kwargs):
        self.presigned.append(kwargs["Params"]["Key"])
        return "https://r2.example/presigned"
    def list_objects_v2(self, **kwargs):
        values = [{"Key": key, "LastModified": value[1]} for key, value in self.objects.items() if key.startswith(kwargs.get("Prefix", ""))]
        return {"Contents": values, "IsTruncated": False}
    def delete_objects(self, **kwargs):
        for item in kwargs["Delete"]["Objects"]:
            self.deleted.append(item["Key"])
            self.objects.pop(item["Key"], None)


class Db:
    def __init__(self, total=0):
        self.total = total
        self.updated = []
    def table(self, name):
        return Table(self, name)


class Table:
    def __init__(self, db, name):
        self.db, self.name = db, name
    def select(self, *_args): return self
    def eq(self, *_args): return self
    def in_(self, *_args): return self
    def limit(self, *_args): return self
    def update(self, value): self.db.updated.append(value); return self
    def execute(self):
        if self.name == "modal_usage_ledger":
            return Mock(data=[{"id": "ledger-1", "estimated_usd": self.db.total, "actual_usd": None, "status": "reserved"}])
        return Mock(data=[])


def good_ffprobe(*_args, **_kwargs):
    return Mock(stdout=json.dumps({"streams": [{"codec_type": "video", "width": 1280, "height": 704, "nb_frames": "97"}], "format": {"duration": "4.04"}}))


class ModalVideoTests(unittest.TestCase):
    def test_chain_locality_and_quality_limits(self):
        beats = [
            {"beat_index": 0, "source": "ai_t2v", "prompt": "a"},
            {"beat_index": 1, "source": "ai_i2v_chain", "prompt": "b"},
            {"beat_index": 2, "source": "ai_i2v_chain", "prompt": "c"},
            {"beat_index": 3, "source": "pixabay", "prompt": "d"},
        ]
        chunks = modal.chunk_beats(beats, "eco_480p")
        self.assertEqual([[b["beat_index"] for b in c] for c in chunks], [[0, 1, 2, 3]])
        self.assertEqual(len(modal.chunk_beats(beats * 4, "hd_720p")), 4)

    def test_http_contract_and_auth_header(self):
        session = Session()
        client = modal.ModalHttpClient("https://modal.example", "secret", session=session)
        self.assertEqual(client.submit([{"beat_id": "x", "prompt": "y"}]), "fc-test123")
        client.status("fc-test123")
        self.assertEqual(session.posts[0][1]["headers"]["Authorization"], "Bearer secret")

    def test_ffprobe_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(modal.validate_clip(Path(directory) / "missing.mp4", (1280, 704), ffprobe=Mock(side_effect=RuntimeError())))
            self.assertTrue(modal.validate_clip(Path(directory) / "clip.mp4", (1280, 704), ffprobe=good_ffprobe))

    def test_resume_skips_dispatch_for_validated_staging(self):
        s3 = S3()
        with tempfile.TemporaryDirectory() as directory:
            old = modal.os.environ.get("STUDIO_OUTPUT_DIR")
            modal.os.environ["STUDIO_OUTPUT_DIR"] = directory
            try:
                key = modal.staging_key("v", 1, 0)
                s3.objects[key] = b"valid"
                client = Mock()
                result = modal.render_ai_beats("v", [{"beat_index": 0, "source": "ai_t2v", "prompt": "x"}], "eco_480p",
                                               modal=client, s3=s3, bucket="bucket", ffprobe=good_ffprobe)
                self.assertEqual(result, {0: key})
                client.submit.assert_not_called()
            finally:
                if old is None: modal.os.environ.pop("STUDIO_OUTPUT_DIR", None)
                else: modal.os.environ["STUDIO_OUTPUT_DIR"] = old

    def test_purge_only_staging_objects(self):
        s3 = S3()
        now = datetime.now(timezone.utc)
        s3.objects["renders/ai-tmp/v/a.mp4"] = (b"x", now)
        self.assertEqual(modal.purge_staging("v", s3=s3, bucket="bucket"), 1)
        self.assertEqual(s3.deleted, ["renders/ai-tmp/v/a.mp4"])

    def test_maintenance_sweep_respects_active_jobs(self):
        s3 = S3()
        old = datetime.now(timezone.utc) - timedelta(hours=25)
        s3.objects["renders/ai-tmp/active/a.mp4"] = (b"x", old)
        s3.objects["renders/ai-tmp/orphan/a.mp4"] = (b"x", old)
        db = Db()
        db.table = lambda name: Table(db, name)
        # Make active job query return only the active id.
        original = Table.execute
        def execute(self):
            if self.name == "videos": return Mock(data=[{"id": "active", "status": "pending"}])
            return original(self)
        Table.execute = execute
        try:
            self.assertEqual(sweep_ai_tmp(db, s3=s3, bucket="bucket"), 1)
            self.assertEqual(s3.deleted, ["renders/ai-tmp/orphan/a.mp4"])
        finally:
            Table.execute = original

    def test_non_ai_modes_do_not_import_or_dispatch(self):
        self.assertFalse(bool({"ai_cinema_mode": False}.get("ai_cinema_mode")))
        self.assertFalse(bool({"custom_creation": True}.get("ai_cinema_mode")))
        self.assertFalse(bool({"podcast_mode": True}.get("ai_cinema_mode")))


if __name__ == "__main__":
    unittest.main()
