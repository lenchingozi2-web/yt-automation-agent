"""Apply the updated seated body performance to the existing unapproved Vitamin D master."""
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image
from supabase import create_client
from worker import (SHOT_SECONDS, picture_track, run, save_fields, storage_preview, stored_metadata,
                    timed_caption_cues, validate_audio, verify_render_geometry, video_details, video_encoder)
from studio_maintenance import preview_filename
from studio_master import MASTER_BUCKET, download_upload_master, part_path, save_upload_master
from studio_presenter import SOURCE, VERSION, extract_window
from studio_presenter_motion import animate_body
from studio_revision import picture_keys, source_picture
from studio_subscription import presenter_shot_plan

VIDEO = "b4652c16-2095-44e8-904f-0620648dda28"


def frame_at(master, frame):
    pixels = subprocess.check_output(["ffmpeg","-v","error","-ss",str(frame/30),"-i",str(master),
        "-frames:v","1","-vf","scale=96:54","-pix_fmt","rgb24","-threads","1","-f","rawvideo","-"])
    return np.frombuffer(pixels,np.uint8).reshape(54,96,3).astype(float)


def repair(directory, db, row):
    info = stored_metadata(row)
    quality = info.get("visual_quality") or {}
    if (row["status"] != "completed" or info.get("publish_status") != "awaiting_review"
            or info.get("publish_approved_at") or info.get("youtube_url")):
        raise RuntimeError("Only an unapproved completed preview can be updated")
    if quality.get("presenter_version") == VERSION:
        return
    if quality.get("presenter_version") != "seated-neural-host-v1":
        raise RuntimeError("Unexpected source presenter version")
    scenes,ratio,_ = video_details(row)
    timeline = info["scene_timeline"]
    if ratio != "16:9" or len(scenes)!=len(timeline):
        raise RuntimeError("Saved edit points do not match the landscape production")
    old = info["upload_master"]
    master = directory/"original.mp4"
    download_upload_master(db,VIDEO,old,master)
    track = picture_track(master)
    width,height = int(track["width"]),int(track["height"])
    total = int(track["nb_frames"])
    if track["has_b_frames"] or (width,height)!=(1920,1080):
        raise RuntimeError("Unexpected master encoding")
    keys = picture_keys(master)
    reference = np.asarray(Image.open(SOURCE).convert("RGB").resize((96,54)),float)
    # Room lighting and shelving on both sides identify the source shot. Exclude captions and face.
    corners = np.zeros((54,96),bool)
    corners[2:33,:19] = corners[2:33,76:] = True
    parts = []
    end = host_frames = 0
    invitation = None
    for scene,entry in zip(scenes,timeline):
        if not entry.get("presenter_shots"):
            continue
        start=round(entry["start"]*30)
        srt=directory/f"captions-{start}.srt"
        srt.write_text(entry["captions"])
        windows=presenter_shot_plan(timed_caption_cues(srt),entry["duration"],SHOT_SECONDS,
                                    scene["narration"],allow_cta=bool(entry["subscription_presenter_seconds"]))
        offset=count=0
        for length,_,cta in windows:
            first=start+offset
            diff=np.mean(np.abs(frame_at(master,first+length//2)[corners]-reference[corners]))
            if diff<15:
                parts.extend(source_picture(master,end,first,keys,directory))
                # Preserve the synchronized neural face from the master. Restore clean
                # studio pixels below the shoulders before reapplying the original captions.
                clean=directory/f"clean-{first}.mp4"
                run(["ffmpeg","-v","error","-ss",str(first/30),"-i",str(master),"-i",str(SOURCE),
                    "-filter_complex_threads","1","-filter_complex",
                    "[0:v]scale=768:432,setsar=1[v];[1:v]scale=768:432,crop=768:208:0:224[body];[v][body]overlay=0:224",
                    "-an","-frames:v",str(length),"-c:v","libx264","-crf","16","-threads","1",str(clean)])
                wav=directory/f"speech-{first}.wav"
                # Extract aligned post-tempo audio with six context frames at each edge.
                lead=min(6,first)
                run(["ffmpeg","-v","error","-ss",str((first-lead)/30),"-i",str(master),
                     "-t",str((length+lead+6)/30),"-vn","-ar","48000","-ac","2","-c:a","pcm_s16le",str(wav)])
                context=directory/f"context-{first}.wav"
                extract_window(wav,context,lead,length)
                motion=directory/f"motion-{first}.mp4"
                animate_body(clean,motion,context,length,(768,432),False,offset)
                shot=directory/f"shot-{first}.mp4"
                style=("PlayResX=1920,PlayResY=1080,FontName=DejaVu Sans,FontSize=54,"
                       "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=3,Shadow=1,"
                       "Alignment=2,MarginV=100,MarginL=80,MarginR=80")
                run(["ffmpeg","-v","error","-i",str(motion),"-vf",
                    f"scale=1920:1080:flags=lanczos,setsar=1,setpts=PTS+{offset}/(30*TB),subtitles='{srt}':force_style='{style}',setpts=PTS-STARTPTS",
                    "-an","-frames:v",str(length),*video_encoder(),str(shot)])
                if int(picture_track(shot)["nb_frames"])!=length:
                    raise RuntimeError("Presenter replacement length mismatch")
                if cta:
                    invitation=(first,length)
                parts.append(shot)
                end=first+length
                host_frames+=length
                count+=1
            elif cta:
                raise RuntimeError("Subscription shot did not match the studio reference")
            offset+=length
        if count!=entry["presenter_shots"]:
            raise RuntimeError("Saved presenter count does not match decoded footage")
    if not host_frames or abs(host_frames/30-quality["presenter_seconds"])>.06:
        raise RuntimeError("Decoded presenter duration disagrees with production timeline")
    parts.extend(source_picture(master,end,total,keys,directory))
    manifest=directory/"picture.ffconcat"
    manifest.write_text("ffconcat version 1.0\n"+"".join(f"file '{p.name}'\n" for p in parts))
    final=directory/"updated.mp4"
    run(["ffmpeg","-v","error","-xerror","-f","concat","-safe","0","-i",str(manifest),"-i",str(master),
         "-map","0:v","-map","1:a","-c","copy","-bsf:v","setts=pts=N*3000:dts=N*3000:duration=3000:time_base=1/90000",
         "-video_track_timescale","90000","-movflags","+faststart",str(final)],timeout=600)
    verify_render_geometry(final,(width,height),total/30)
    validate_audio(final,expected=total/30)
    def audio_digest(path):
        return subprocess.check_output(["ffmpeg","-v","error","-i",str(path),"-map","0:a:0","-c","copy","-f","hash","-"])
    if audio_digest(master)!=audio_digest(final):
        raise RuntimeError("Original narration changed")
    if not invitation:
        raise RuntimeError("No spoken subscribe shot to verify")
    first,length=invitation
    run(["ffmpeg","-y","-v","error","-ss",str(first/30),"-i",str(final),"-t",str(length/30),
         "-vf","scale=768:432","-c:v","libx264","-threads","1","-c:a","aac","-movflags","+faststart","verified-invitation.mp4"])
    print(f"Subscribe invitation starts at {first/30:.3f} seconds and lasts {length/30:.3f} seconds", flush=True)
    preview=storage_preview(final,timeline)
    validate_audio(preview,expected=total/30)
    bucketname=os.getenv("SUPABASE_VIDEO_BUCKET","renders")
    bucket=db.storage.from_(bucketname)
    name=preview_filename(row)
    new=save_upload_master(db,VIDEO,final,preview,bucketname,name,force_master=True)
    data=preview.read_bytes()
    # Claim the preview after the replacement master is durable. Studio only
    # accepts publish approval on completed rows. Keep its normal storage key.
    save_fields(db,row,guard_snapshot=True,status="rendering",
                progress_note="Saving verified seated presenter performance")
    try:
        bucket.upload(name,data,file_options={"content-type":"video/mp4","upsert":"true"})
    except Exception:
        save_fields(db,row,guard_snapshot=True,status="completed",progress_note="MP4 and thumbnail ready for review.")
        raise
    url=bucket.get_public_url(name).rstrip("?")+"?v="+hashlib.sha256(data).hexdigest()[:12]
    save_fields(db,row,guard_snapshot=True,status="completed",progress_note="MP4 and thumbnail ready for review.",video_url=url,storage_url=url,upload_master=new,
                visual_quality={**quality,"presenter_version":VERSION})
    print(f"Verified {total} frames and identical narration; updated {host_frames} presenter frames",flush=True)
    # Delete only superseded objects after guarded pointer swap.
    if old["sha256"]!=new["sha256"]:
        db.storage.from_(MASTER_BUCKET).remove([part_path(VIDEO,old["sha256"],i) for i in range(old["parts"])])


if __name__=="__main__":
    db=create_client(os.getenv("SUPABASE_URL") or os.environ["NEXT_PUBLIC_SUPABASE_URL"],
                     os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.environ["SUPABASE_KEY"])
    row=db.table("videos").select("*").eq("id",VIDEO).single().execute().data
    with tempfile.TemporaryDirectory() as temp:
        repair(Path(temp),db,row)
