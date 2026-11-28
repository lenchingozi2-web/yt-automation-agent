"""Cheap upload eligibility check, independent from expensive render setup."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from studio_publish import completed_probe_rows, credential_version, publication_due, thumbnail_due


def uploads_pending(read, version: str, now: datetime) -> bool:
    if not version:
        return False
    return any(publication_due(row, version, now) or thumbnail_due(row, version, now)
               for row in completed_probe_rows(read))


def queue_work(read, version: str, now: datetime, force_render: bool = False) -> tuple[bool, bool]:
    render = force_render or bool(read("select=id&status=in.(pending,rendering)&limit=1"))
    return render, uploads_pending(read, version, now)


def main():
    url = (os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY") or ""
    headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key

    def read(query):
        with urlopen(Request(url + "/rest/v1/videos?" + query, headers=headers), timeout=15) as response:
            return json.load(response)

    try:
        render, publish = queue_work(read, credential_version(), datetime.now(timezone.utc),
                                     os.getenv("STUDIO_FORCE_RENDER") == "true")
    except Exception as error:
        # A cheap probe failure must not strand an approved, recoverable upload.
        print("Upload probe unavailable; checking with the worker:", type(error).__name__)
        render = publish = True
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("render=" + str(render).lower() + "\npublish=" + str(publish).lower() + "\n")
    print("Rendering required:", render, "Approved upload work:", publish)


if __name__ == "__main__":
    main()
