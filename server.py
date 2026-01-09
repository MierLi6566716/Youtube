import shutil
import uuid
from pathlib import Path
from typing import List

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

import os
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "0"

from automation import (
    elevenlabs_tts_to_file,
    probe_duration_seconds,
    make_sentence_subtitles_srt,
    build_slideshow_video_with_audio,
    youtube_upload_video,
    youtube_set_thumbnail,
)

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "jobs"
FONTS_DIR = BASE_DIR / "fonts"

JOBS_DIR.mkdir(exist_ok=True)
FONTS_DIR.mkdir(exist_ok=True)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # MVP
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def home():
    # Serve the frontend so fetch("/api/create") works cleanly.
    return FileResponse(str(BASE_DIR / "index.html"))


@app.post("/api/create")
async def create_video(
    title: str = Form(...),
    description: str = Form(...),
    scriptText: str = Form(...),
    coverImage: UploadFile = File(...),
    slideshowImages: List[UploadFile] = File(...),  # expects exactly 6
    bgMusic: UploadFile = File(...),
    outroMusic: UploadFile = File(...),
):
    # ---- Validate
    if len(slideshowImages) != 6:
        raise HTTPException(status_code=400, detail="Need exactly 6 slideshowImages (slides 1..6).")
    if not title.strip():
        raise HTTPException(status_code=400, detail="Title is empty.")
    if not scriptText.strip():
        raise HTTPException(status_code=400, detail="scriptText is empty.")

    # ---- Create job folders
    job_id = str(uuid.uuid4())[:8]
    job_dir = JOBS_DIR / job_id
    input_dir = job_dir / "input"
    output_dir = job_dir / "output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # ---- Save uploads
    def save_upload(upload: UploadFile, dest: Path):
        with dest.open("wb") as f:
            shutil.copyfileobj(upload.file, f)

    cover_ext = Path(coverImage.filename).suffix.lower() or ".jpg"
    cover_path = input_dir / f"cover{cover_ext}"
    save_upload(coverImage, cover_path)

    slide_paths: List[Path] = []
    for i, img in enumerate(slideshowImages, start=1):
        ext = Path(img.filename).suffix.lower() or ".jpg"
        p = input_dir / f"slide_{i:02d}{ext}"
        save_upload(img, p)
        slide_paths.append(p)

    bg_path = input_dir / "bg.mp3"
    outro_path = input_dir / "outro.mp3"
    save_upload(bgMusic, bg_path)
    save_upload(outroMusic, outro_path)

    # ---- 1) ElevenLabs: script -> narration.mp3
    narration_path = input_dir / "narration.mp3"
    elevenlabs_tts_to_file(text=scriptText, out_path=narration_path)

    # ---- 2) Build sentence-level subtitles from narration (SRT)
    srt_path = input_dir / "subs.srt"
    make_sentence_subtitles_srt(narration_path=narration_path, srt_path=srt_path)

    # ---- 3) Durations
    narration_sec = probe_duration_seconds(narration_path)
    outro_sec = probe_duration_seconds(outro_path)
    total_sec = narration_sec + outro_sec
    if total_sec <= 0.1:
        raise HTTPException(status_code=500, detail="Audio durations invalid (too short).")

    # ---- 4) Render final video (slides + transitions + subtitles + audio)
    final_video_path = output_dir / "final.mp4"

    # Font name can be picky. We also give fontsdir so libass can find the file.
    build_slideshow_video_with_audio(
        slide_paths=slide_paths,
        narration_path=narration_path,
        bg_music_path=bg_path,
        outro_music_path=outro_path,
        output_video_path=final_video_path,
        total_duration_sec=total_sec,
        narration_duration_sec=narration_sec,
        width=1280,
        height=720,
        transition_sec=0.8,
        subtitles_srt=srt_path,
        fonts_dir=FONTS_DIR,
        font_name="Source Han Serif SC",  # 思源宋体 commonly maps to Source Han Serif
    )

    # ---- 5) Upload to YouTube and set thumbnail (cover image)
    video_id = youtube_upload_video(
        video_path=final_video_path,
        title=title,
        description=description,
        privacy_status="unlisted",  # change to "public" when ready
    )
    youtube_set_thumbnail(video_id=video_id, thumbnail_path=cover_path)

    return JSONResponse(
        {
            "ok": True,
            "jobId": job_id,
            "videoId": video_id,
            "finalVideoPath": str(final_video_path),
            "subsPath": str(srt_path),
        }
    )
