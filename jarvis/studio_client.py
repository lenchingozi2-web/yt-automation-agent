"""Lightweight stdlib client for LenxiQ Studio MCP (/api/mcp) and optional Supabase REST."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .state_machine import assert_not_promotions_action, assert_schedule_safe


DEFAULT_MCP_URL = "https://lenxiq-studio.lenxiq.workers.dev/api/mcp"


class StudioClientError(RuntimeError):
    pass


class LenxiQMcpClient:
    """Minimal JSON-RPC 2.0 client for the Cloudflare-hosted LenxiQ Studio MCP server."""

    def __init__(self, url: str | None = None, token: str | None = None, timeout: int = 45) -> None:
        self.url = (url or os.getenv("LENXIQ_MCP_URL") or DEFAULT_MCP_URL).strip()
        self.token = (token or os.getenv("LENXIQ_MCP_TOKEN") or "").strip()
        self.timeout = timeout
        self._seq = 0

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        assert_not_promotions_action(name)
        args = dict(arguments or {})
        assert_not_promotions_action(args)
        if name == "stage_youtube_upload":
            privacy = str(args.get("privacy_status") or "private")
            if privacy.lower() != "private" or args.get("publish_now") is True or args.get("immediate") is True:
                assert_schedule_safe(privacy, "2000-01-01T00:00:00+00:00")
            if int(args.get("schedule_minutes", 60)) < 60:
                args["schedule_minutes"] = 60

        if not self.configured:
            raise StudioClientError("LENXIQ_MCP_TOKEN is not configured.")
        self._seq += 1
        payload = json.dumps({
            "jsonrpc": "2.0",
            "id": self._seq,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.token}",
                "User-Agent": "LenxiQ-Jarvis/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
            raise StudioClientError(f"MCP HTTP {exc.code} on {name}: {detail}") from exc
        if raw.get("error"):
            raise StudioClientError(f"MCP error on {name}: {raw['error']}")
        result = raw.get("result") or {}
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        content = result.get("content") or []
        if content and isinstance(content[0], dict) and content[0].get("text"):
            try:
                return json.loads(content[0]["text"])
            except Exception:
                return {"ok": not result.get("isError"), "text": content[0]["text"]}
        return {"ok": not result.get("isError"), "raw": result}

    def list_queue(self, limit: int = 30, status: str | None = None) -> list[dict[str, Any]]:
        args: dict[str, Any] = {"limit": limit}
        if status:
            args["status"] = status
        res = self.call_tool("list_queue", args)
        return list((res.get("data") or {}).get("jobs") or res.get("jobs") or [])

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        res = self.call_tool("get_job_status", {"job_id": job_id})
        return dict((res.get("data") or {}).get("job") or res.get("job") or res)

    def search_podcast_assets(self, query: str, *, verified_only: bool = True, limit: int = 12) -> list[dict[str, Any]]:
        res = self.call_tool("search_podcast_assets", {
            "query": query,
            "verified_only": verified_only,
            "exclude_restricted": True,
            "limit": limit,
        })
        return list((res.get("data") or {}).get("assets") or res.get("assets") or [])

    def estimate_podcast_cost(self, script: str, *, lipsync_enabled: bool = True, aspect_ratio: str = "16:9") -> dict[str, Any]:
        return self.call_tool("estimate_podcast_cost", {
            "script": script,
            "lipsync_enabled": lipsync_enabled,
            "aspect_ratio": aspect_ratio,
        })

    def create_podcast_job(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.call_tool("create_podcast_job", args)

    def stage_youtube_upload(self, args: dict[str, Any]) -> dict[str, Any]:
        return self.call_tool("stage_youtube_upload", args)

    def list_channel_videos(self, limit: int = 20) -> list[dict[str, Any]]:
        res = self.call_tool("list_channel_videos", {"limit": limit})
        return list((res.get("data") or {}).get("videos") or res.get("videos") or [])

    def get_video_performance(self, video_id: str, days: int = 28) -> dict[str, Any]:
        res = self.call_tool("get_video_performance", {"video_id": video_id, "days": days})
        return dict(res.get("data") or res)

    def list_optimization_proposals(self, limit: int = 25, status: str | None = None) -> list[dict[str, Any]]:
        args: dict[str, Any] = {"limit": limit}
        if status:
            args["status"] = status
        res = self.call_tool("list_optimization_proposals", args)
        return list((res.get("data") or {}).get("proposals") or res.get("proposals") or [])

    def propose_channel_optimization(self, args: dict[str, Any]) -> dict[str, Any]:
        assert_not_promotions_action(args)
        return self.call_tool("propose_channel_optimization", args)


class SupabaseRestClient:
    """Minimal stdlib Supabase REST helper used for Auto long/teaser-short job creation."""

    def __init__(self, url: str | None = None, key: str | None = None, timeout: int = 25) -> None:
        self.url = (url or os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL") or "").rstrip("/")
        self.key = (key or os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY") or "").strip()
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.url and self.key)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"apikey": self.key, "Content-Type": "application/json", "User-Agent": "LenxiQ-Jarvis/1.0"}
        if not self.key.startswith("sb_secret_"):
            headers["Authorization"] = f"Bearer {self.key}"
        if extra:
            headers.update(extra)
        return headers

    def get_video(self, video_id: str) -> dict[str, Any] | None:
        if not self.configured:
            return None
        query = urllib.parse.urlencode({"id": f"eq.{video_id}", "select": "*", "limit": "1"})
        req = urllib.request.Request(f"{self.url}/rest/v1/videos?{query}", headers=self._headers(), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        return rows[0] if rows else None

    def insert_video(self, row: dict[str, Any]) -> dict[str, Any]:
        if not self.configured:
            raise StudioClientError("Supabase credentials are not configured.")
        req = urllib.request.Request(
            f"{self.url}/rest/v1/videos",
            data=json.dumps(row).encode("utf-8"),
            headers=self._headers({"Prefer": "return=representation"}),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        return rows[0] if isinstance(rows, list) and rows else row
