"""Deterministic production slot, quality and bounded resource helpers."""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from .state_machine import LAGOS_TZ, SLOT_CRON_TO_WAT, WAT_PRODUCTION_SLOTS

SLOT_ACTIONS={"01:00":{"podcast_1"},"05:00":{"auto_short"},"09:00":{"podcast_2"},"13:00":{"auto_long"},"17:00":set(),"21:00":set()}

def slot_from_cron(cron:str|None, now:datetime, scheduled_day:str|None=None)->tuple[str,str]:
    day=scheduled_day or now.astimezone(LAGOS_TZ).date().isoformat()
    slot=SLOT_CRON_TO_WAT.get(str(cron or ""))
    if slot:return day,slot
    local=now.astimezone(LAGOS_TZ);slot=next((x for x in WAT_PRODUCTION_SLOTS if int(x[:2])==local.hour),None)
    if not slot:raise ValueError("Unrecognized WAT slot; refusing to guess.")
    return day,slot

def next_wat_slot(now:datetime)->str:
    local=now.astimezone(LAGOS_TZ)
    for slot in WAT_PRODUCTION_SLOTS:
        candidate=datetime.fromisoformat(f"{local.date().isoformat()}T{slot}:00+01:00")
        if candidate>local:return candidate.isoformat()
    return f"{(local.date()+timedelta(days=1)).isoformat()}T{WAT_PRODUCTION_SLOTS[0]}:00+01:00"

def stable_concept_id(course:str,title:str)->str:
    slug=re.sub(r"[^a-z0-9]+"," ",title.lower()).strip()
    return f"{course.lower().replace(' ','-')}-{hashlib.sha256((course.lower()+'|'+slug).encode()).hexdigest()[:16]}"

def extract_concept_candidates(course:str,source_files:list[dict[str,Any]],text:str)->list[dict[str,Any]]:
    sources=sorted({str(x.get('id')) for x in source_files if x.get('id')}); found={}
    for block in re.split(r"\n{2,}",text):
        block=block.strip();first=next((x.strip(' #*\t-') for x in block.splitlines() if x.strip()),'')
        if len(block)<18 or not first or not re.search(r"(?i)\b(mcq|q\d+|question|essay|theory|practical|ospe|osce|viva|spotter|histology|mechanism|pathogenesis)\b",block):continue
        title=first[:180];cid=stable_concept_id(course,title)
        found[cid]={"concept_id":cid,"course":course,"source_drive_file_ids":sources,"concept_title":title,"subtopics_covered":[],"mcq_ids_or_hashes_used":[],"practical_items_used":[],"episode_number":None,"target_duration_min":30,"status":"discovered","studio_job_id":None,"youtube_video_id":None,"retry_count":0,"timestamps":{"discovered_at":datetime.now(LAGOS_TZ).isoformat()}}
    return list(found.values())

def merge_concept_ledger(path:Path,concepts:list[dict[str,Any]])->dict[str,Any]:
    try: current=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except (OSError,ValueError):current={}
    rows={str(x.get('concept_id')):x for x in current.get('concepts',[]) if isinstance(x,dict)}
    for x in concepts:
        old=rows.get(x['concept_id'])
        if old is None:rows[x['concept_id']]=x
        else:
            old['source_drive_file_ids']=sorted(set(old.get('source_drive_file_ids',[]))|set(x['source_drive_file_ids']))
            old.setdefault('timestamps',{})['last_seen_at']=datetime.now(LAGOS_TZ).isoformat()
    result={"schema_version":1,"updated_at":datetime.now(LAGOS_TZ).isoformat(),"concepts":list(rows.values())}
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n');tmp.replace(path)
    return result

def podcast_quality(script:str)->dict[str,Any]:
    words=len(re.findall(r"\b[\w'-]+\b",script));a=len(re.findall(r"(?im)^\s*HOST_A\s*:",script));b=len(re.findall(r"(?im)^\s*HOST_B\s*:",script));ratio=a/max(1,a+b)
    acts=len(re.findall(r"(?im)^\s*ACT\s+[1-4]\b",script));exam=bool(re.search(r"(?i)\b(mcq|option [a-e]|viva|spotter|examiner|practical)\b",script))
    return {"passed":4500<=words<=5200 and a>=16 and b>=16 and .35<=ratio<=.65 and acts==4 and exam,"word_count":words,"host_a_turns":a,"host_b_turns":b,"host_a_ratio":round(ratio,3),"acts":acts,"exam_content":exam}

def auto_quality(draft:dict[str,Any],slot:str)->dict[str,Any]:
    seconds=int(draft.get('duration_seconds') or 0);scenes=draft.get('scenes') if isinstance(draft.get('scenes'),list) else []
    spoken=' '.join(str(s.get('narration') or '') for s in scenes if isinstance(s,dict));words=len(re.findall(r"\b[\w'-]+\b",spoken))
    passed=(60<=seconds<=180 and 100<=words<=500) if slot=='auto_short' else (600<=seconds<=1800 and 1600<=words<=5200)
    return {"passed":passed,"duration_seconds":seconds,"word_count":words}

def default_resource_budget(day:str)->dict[str,Any]:
    return {"schema_version":1,"day_lagos":day,"youtube_data_api":{"daily_limit":10000,"estimated_units":0,"reserved_units":0,"unknown_external_usage":True},"youtube_video_inserts":{"daily_limit":100,"used":0,"reserved":0},"studio_jobs":{"daily_limit":4,"used":0,"reserved":0},"github_actions_minutes":{"estimated_jarvis":0,"hard_stop_minutes":0},"r2":{"bucket":"lenxiq-custom-assets","observed_payload_bytes":None,"cleaned_render_prefix_days":7},"updated_at":datetime.now(LAGOS_TZ).isoformat()}

def load_resource_budget(path:Path,day:str)->dict[str,Any]:
    try:v=json.loads(path.read_text()) if path.exists() else {}
    except (OSError,ValueError):v={}
    return v if v.get('day_lagos')==day else default_resource_budget(day)

def save_resource_budget(path:Path,budget:dict[str,Any])->None:
    budget['updated_at']=datetime.now(LAGOS_TZ).isoformat();path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(budget,indent=2,ensure_ascii=False)+'\n');tmp.replace(path)

def assert_resource_capacity(budget:dict[str,Any],*,studio_jobs:int=0,youtube_units:int=0,inserts:int=0)->None:
    j=budget['studio_jobs'];u=budget['youtube_data_api'];v=budget['youtube_video_inserts']
    if int(j.get('used',0))+int(j.get('reserved',0))+studio_jobs>int(j['daily_limit']):raise RuntimeError('Daily Studio production cap reached; no render was queued.')
    if int(u.get('estimated_units',0))+int(u.get('reserved_units',0))+youtube_units>int(u['daily_limit']):raise RuntimeError('YouTube Data API quota guard blocked this operation.')
    if int(v.get('used',0))+int(v.get('reserved',0))+inserts>int(v['daily_limit']):raise RuntimeError('YouTube videos.insert daily cap reached; no upload started.')
