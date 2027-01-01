"""Quota-safe Phase 2 channel feedback helpers (stdlib only)."""
from __future__ import annotations
import json, os, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from .state_machine import LAGOS_TZ

DAILY_CAP = 10_000
UPLOAD_RESERVE = 1_800
UNIT_COST = {"videos.insert":1600,"playlistItems.insert":50,"playlistItems.list":1,"playlists.list":1,"playlists.insert":50,"commentThreads.insert":50,"commentThreads.list":1,"videos.list":1,"videos.update":50,"channels.list":1}
COURSE_PLAYLISTS = ("Anatomical Pathology","Pharmacology","Medical Microbiology","Chemical Pathology","Haematology & Immunology","Auto-Videos")

def reserve_quota(budget: dict[str, Any], operation: str, *, hygiene: bool = True) -> None:
    cost = UNIT_COST[operation]
    api = budget.setdefault("youtube_data_api", {})
    used = int(api.get("estimated_units", 0)) + int(api.get("reserved_units", 0))
    if used + cost > DAILY_CAP or (hygiene and DAILY_CAP - used - cost < UPLOAD_RESERVE):
        raise RuntimeError("YouTube quota guard preserved the scheduled-upload reserve; hygiene action skipped.")
    api["estimated_units"] = used + cost
    api["daily_limit"] = DAILY_CAP
    api.setdefault("operations", {})[operation] = int(api.setdefault("operations", {}).get(operation, 0)) + 1

def _token() -> str:
    raw = os.getenv("YOUTUBE_TOKEN_JSON", "")
    if not raw: raise RuntimeError("YouTube OAuth is not configured.")
    try: cfg = json.loads(raw)
    except ValueError as exc: raise RuntimeError("YouTube OAuth configuration is invalid.") from exc
    data = urllib.parse.urlencode({"client_id":cfg.get("client_id"),"client_secret":cfg.get("client_secret"),"refresh_token":cfg.get("refresh_token"),"grant_type":"refresh_token"}).encode()
    req=urllib.request.Request(str(cfg.get("token_uri") or "https://oauth2.googleapis.com/token"),data=data,method="POST")
    with urllib.request.urlopen(req,timeout=20) as response: token=json.loads(response.read())
    if not token.get("access_token"): raise RuntimeError("YouTube OAuth refresh failed.")
    return str(token["access_token"])

def youtube_request(method: str, path: str, *, params: dict[str, Any] | None=None, body: dict[str,Any] | None=None) -> dict[str,Any]:
    url="https://www.googleapis.com/youtube/v3/"+path
    if params: url += "?"+urllib.parse.urlencode(params,doseq=True)
    data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(url,data=data,method=method,headers={"Authorization":"Bearer "+_token(),"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=25) as response: return json.loads(response.read())

PUSH_SEVERITIES = {"critical", "action_needed", "opportunity"}

def _notify_studio_push(*, severity: str, title: str, summary: str, action_url: str, alert_id: str) -> None:
    """Best-effort Phase 2B relay to the Studio Web Push sender; never raises."""
    if severity not in PUSH_SEVERITIES: return
    token = (os.getenv("JARVIS_PUSH_TOKEN") or os.getenv("LENXIQ_MCP_TOKEN") or "").strip()
    if not token:
        print("Jarvis push relay skipped: JARVIS_PUSH_TOKEN/LENXIQ_MCP_TOKEN not configured.", flush=True); return
    base = (os.getenv("LENXIQ_STUDIO_URL") or "https://lenxiq-studio.lenxiq.workers.dev").rstrip("/")
    body_dict: dict[str, Any] = {"severity": severity, "title": title, "spoken_summary": summary, "action_url": action_url or None}
    if alert_id: body_dict["alert_id"] = alert_id
    req = urllib.request.Request(base + "/api/jarvis/push/send", data=json.dumps(body_dict).encode(), method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": "LenxiQ-Jarvis/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10): pass
    except Exception as exc:  # Studio/VAPID may be unconfigured; alerts in Supabase still stand.
        print(f"Jarvis push relay deferred ({type(exc).__name__}).", flush=True)

def write_alert(supabase: Any, *, severity: str, title: str, summary: str, action_url: str="", needs_reply: bool=False) -> bool:
    if not supabase.configured: return False
    req=urllib.request.Request(f"{supabase.url}/rest/v1/jarvis_alerts",data=json.dumps({"severity":severity,"title":title,"spoken_summary":summary,"action_url":action_url or None,"needs_reply":needs_reply}).encode(),headers=supabase._headers({"Prefer":"return=representation"}),method="POST")
    with urllib.request.urlopen(req,timeout=supabase.timeout) as resp: raw=resp.read()
    alert_id = ""
    try:
        rows = json.loads(raw) if raw else []
        if isinstance(rows, list) and rows and isinstance(rows[0], dict): alert_id = str(rows[0].get("id") or "")
    except ValueError: pass
    _notify_studio_push(severity=severity, title=title, summary=summary, action_url=action_url, alert_id=alert_id)
    return True

def record_comment_signals(path: Path, comments: list[dict[str,Any]], *, day: str) -> dict[str,Any]:
    try: doc=json.loads(path.read_text()) if path.exists() else {}
    except (OSError,ValueError): doc={}
    rows=list(doc.get("signals",[])) if isinstance(doc,dict) else []
    seen={str(x.get("comment_id")) for x in rows if isinstance(x,dict)}
    for c in comments:
        cid=str(c.get("id") or "")
        text=str(c.get("text") or "").strip()
        if not cid or cid in seen or not text: continue
        rows.append({"comment_id":cid,"text":text[:1200],"video_id":c.get("video_id"),"category":"student_question_or_feedback","captured_day_lagos":day})
        seen.add(cid)
    result={"schema_version":1,"updated_at":datetime.now(LAGOS_TZ).isoformat(),"signals":rows[-500:]}
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n")
    return result

def ensure_course_playlists(budget: dict[str,Any], cache: dict[str,str]) -> dict[str,str]:
    reserve_quota(budget,"playlists.list")
    rows=youtube_request("GET","playlists",params={"part":"id,snippet","mine":"true","maxResults":50}).get("items",[])
    by_title={str((x.get("snippet") or {}).get("title") or ""):str(x.get("id") or "") for x in rows}
    for title in COURSE_PLAYLISTS:
        if cache.get(title) and cache[title] in {str(x.get("id")) for x in rows}: continue
        if title in by_title:
            cache[title]=by_title[title]; continue
        reserve_quota(budget,"playlists.insert")
        created=youtube_request("POST","playlists",params={"part":"snippet,status"},body={"snippet":{"title":title,"description":f"LenxiQ MBBS course playlist: {title}. Exam-focused podcasts, practicals, theory and MCQs."},"status":{"privacyStatus":"public"}})
        cache[title]=str(created.get("id") or "")
    return cache

def verified_video_details(budget:dict[str,Any], video_id:str)->dict[str,Any]|None:
    reserve_quota(budget,"videos.list")
    rows=youtube_request("GET","videos",params={"part":"snippet,status,statistics","id":video_id}).get("items",[])
    return rows[0] if rows else None

def attach_to_playlist(budget:dict[str,Any], video_id:str, playlist_id:str, cache:set[str])->bool:
    key=f"{playlist_id}:{video_id}"
    if key in cache:return False
    reserve_quota(budget,"playlistItems.list")
    rows=youtube_request("GET","playlistItems",params={"part":"contentDetails","playlistId":playlist_id,"videoId":video_id,"maxResults":1}).get("items",[])
    if rows: cache.add(key); return False
    reserve_quota(budget,"playlistItems.insert")
    youtube_request("POST","playlistItems",params={"part":"snippet"},body={"snippet":{"playlistId":playlist_id,"resourceId":{"kind":"youtube#video","videoId":video_id}}})
    cache.add(key);return True

def post_short_funnel(budget:dict[str,Any],short_id:str,target_id:str,title:str)->str:
    reserve_quota(budget,"commentThreads.insert")
    text=f"Continue your exam prep with this full lesson: https://www.youtube.com/watch?v={target_id}\n\nWatch next: {title}"
    row=youtube_request("POST","commentThreads",params={"part":"snippet"},body={"snippet":{"videoId":short_id,"topLevelComment":{"snippet":{"textOriginal":text}}}})
    return str(row.get("id") or "")

def channel_totals(budget:dict[str,Any])->dict[str,Any]:
    reserve_quota(budget,"channels.list")
    rows=youtube_request("GET","channels",params={"part":"statistics","mine":"true"}).get("items",[])
    return (rows[0].get("statistics") or {}) if rows else {}
