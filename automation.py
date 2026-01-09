# automation.py
# -*- coding: utf-8 -*-

import os
import json
import re
import subprocess
from pathlib import Path
from typing import List, Tuple, Optional

import requests
from dotenv import load_dotenv
from PIL import Image

# Optional (only used if you call whisper functions)
try:
    from faster_whisper import WhisperModel
except Exception:
    WhisperModel = None

# Optional (only used if you call YouTube functions)
try:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.oauth2.credentials import Credentials
except Exception:
    build = MediaFileUpload = InstalledAppFlow = Credentials = None


# =========================
# Env
# =========================
load_dotenv()

ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "")
ELEVENLABS_MODEL_ID = os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")

# YouTube
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
CLIENT_SECRETS_FILE = os.environ.get("YOUTUBE_CLIENT_SECRETS", "client_secrets.json")
TOKEN_FILE = os.environ.get("YOUTUBE_TOKEN_FILE", "token.json")


# =========================
# Robust FFmpeg runner
# =========================
def _run_ffmpeg(cmd: List[str]) -> None:
    """
    Run ffmpeg and raise a readable error (shows last ~4000 chars of stderr).
    """
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        tail = (p.stderr or "")[-4000:]
        raise RuntimeError(f"ffmpeg failed (code={p.returncode}). stderr tail:\n{tail}")


def _run_ffprobe(cmd: List[str]) -> str:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        tail = (p.stderr or "")[-2000:]
        raise RuntimeError(f"ffprobe failed (code={p.returncode}). stderr tail:\n{tail}")
    return (p.stdout or "").strip()


def _has_audio_stream(video_path: Path) -> bool:
    """
    True if video has at least one audio stream.
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "csv=p=0",
        str(video_path),
    ]
    try:
        out = subprocess.check_output(cmd, text=True).strip()
        return bool(out)
    except Exception:
        return False


def _escape_for_subtitles_filter(path: Path) -> str:
    """
    Escape path for ffmpeg subtitles filter (handles mac paths with spaces/parentheses).
    """
    s = str(path.resolve())
    s = s.replace("\\", "\\\\")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


# =========================
# Duration helpers
# =========================
def probe_duration_seconds(path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    out = _run_ffprobe(cmd)
    try:
        return float(out)
    except Exception:
        raise RuntimeError(f"Could not parse duration from ffprobe output: {out!r}")


# =========================
# TTS
# =========================
def elevenlabs_tts_to_file(text: str, out_path: Path) -> None:
    if not ELEVENLABS_API_KEY or not ELEVENLABS_VOICE_ID:
        raise RuntimeError("Please set ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in .env")

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}"
    headers = {
        "xi-api-key": ELEVENLABS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    payload = {
        "text": text,
        "model_id": ELEVENLABS_MODEL_ID,
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
    }

    r = requests.post(url, headers=headers, data=json.dumps(payload), timeout=180)
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs error {r.status_code}: {r.text[:500]}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(r.content)


def edge_tts_to_file(text: str, out_path: Path) -> None:
    """
    Microsoft Edge TTS (free). Requires: pip install edge-tts
    """
    try:
        import asyncio
        import edge_tts
    except Exception as e:
        raise RuntimeError("edge-tts not installed. Run: pip install edge-tts") from e

    async def _generate():
        voice = "zh-CN-YunyangNeural"
        rate = "-20%"
        pitch = "-11Hz"
        communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await communicate.save(str(out_path))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(_generate())


# =========================
# Image normalization (fixes your "Invalid data found when processing input")
# =========================
def normalize_image_to_jpg(input_path: Path, output_path: Path) -> None:
    """
    Converts *anything* into a real JPG that ffmpeg can read reliably.
    Tries PIL first, then falls back to ffmpeg decode.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # 1) Try PIL
    try:
        img = Image.open(input_path)
        img.load()
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            if img.mode in ("RGBA", "LA"):
                bg.paste(img, mask=img.split()[-1])
            else:
                bg.paste(img)
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        img.save(output_path, "JPEG", quality=95)
        return
    except Exception:
        pass

    # 2) Fallback: use ffmpeg to decode and re-encode one frame
    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_path),
        "-frames:v", "1",
        "-q:v", "2",
        str(output_path),
    ]
    _run_ffmpeg(cmd)


def convert_image_to_jpg(input_path: Path, output_path: Path) -> None:
    """
    Backwards compatible wrapper (your app.py already imports this).
    """
    normalize_image_to_jpg(input_path, output_path)

# add near your converter function
convert_any_image_to_jpg = convert_image_to_jpg


# =========================
# Subtitles (.srt)
# =========================
def format_srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def split_text_to_lines(text: str, max_chars: int = 40) -> List[str]:
    text = (text or "").strip()
    if not text:
        return []

    # keep punctuation as part of the chunk
    parts = re.split(r"([。！？；，\.\!\?;,])", text)
    lines: List[str] = []
    cur = ""

    i = 0
    while i < len(parts):
        token = parts[i]
        punct = parts[i + 1] if i + 1 < len(parts) else ""
        chunk = (token + punct).strip()
        if not chunk:
            i += 1
            continue

        if len(cur) + len(chunk) <= max_chars:
            cur += chunk
        else:
            if cur.strip():
                lines.append(cur.strip())
            cur = chunk
        i += 2

    if cur.strip():
        lines.append(cur.strip())
    return lines


def create_srt_from_text(
    text: str,
    duration: float,
    srt_path: Path,
    max_chars_per_line: int = 40,
) -> None:
    lines = split_text_to_lines(text, max_chars_per_line)
    srt_path.parent.mkdir(parents=True, exist_ok=True)

    if not lines or duration <= 0:
        srt_path.write_text("", encoding="utf-8")
        return

    time_per_line = duration / len(lines)
    out: List[str] = []
    for idx, line in enumerate(lines, start=1):
        start_time = (idx - 1) * time_per_line
        end_time = idx * time_per_line
        out.append(str(idx))
        out.append(f"{format_srt_time(start_time)} --> {format_srt_time(end_time)}")
        out.append(line)
        out.append("")
    srt_path.write_text("\n".join(out), encoding="utf-8")


# =========================
# Whisper lyric extraction (optional)
# =========================
def extract_lyrics_from_audio(audio_path: Path) -> List[str]:
    if WhisperModel is None:
        raise RuntimeError("faster-whisper not installed. Run: pip install faster-whisper")

    model = WhisperModel("small", device="auto", compute_type="int8")
    segments, _ = model.transcribe(str(audio_path), vad_filter=True, language="zh")

    lyrics: List[str] = []
    for seg in segments:
        text = (seg.text or "").strip()
        if not text:
            continue
        lines = re.split(r"[。！？\n]", text)
        for line in lines:
            line = line.strip()
            if line:
                lyrics.append(line)
    return lyrics


def extract_lyrics_with_timestamps(audio_path: Path) -> List[Tuple[float, float, str]]:
    if WhisperModel is None:
        raise RuntimeError("faster-whisper not installed. Run: pip install faster-whisper")

    model = WhisperModel("small", device="auto", compute_type="int8")
    segments, _ = model.transcribe(
        str(audio_path),
        vad_filter=True,
        language="zh",
        word_timestamps=False,
    )

    out: List[Tuple[float, float, str]] = []
    for seg in segments:
        text = (seg.text or "").strip()
        if not text:
            continue
        lines = [x.strip() for x in re.split(r"[。！？\n]", text) if x.strip()]
        if not lines:
            continue

        dur = float(seg.end - seg.start)
        if len(lines) == 1:
            out.append((float(seg.start), float(seg.end), lines[0]))
        else:
            per = dur / len(lines)
            for i, line in enumerate(lines):
                st = float(seg.start + i * per)
                en = float(seg.start + (i + 1) * per)
                out.append((st, en, line))
    return out


# =========================
# Thumbnail title (optional)
# =========================
def get_chinese_font_path() -> str:
    import platform
    system = platform.system()

    if system == "Linux":
        fonts = [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        ]
    elif system == "Darwin":
        fonts = [
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
        ]
    elif system == "Windows":
        fonts = [
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "C:/Windows/Fonts/simsun.ttc",
        ]
    else:
        fonts = []

    for f in fonts:
        if Path(f).exists():
            return f

    # fallback to a generic name; libass will try to match
    return "Arial"


def burn_title_on_image(
    image_path: Path,
    title_line1: str,
    title_line2: str,
    output_path: Path,
    font_size: int = 200,
    line1_color: str = "white",
    line1_border: str = "black",
    line2_color: str = "yellow",
    line2_border: str = "black",
    border_width: int = 10,
    font_file: Optional[str] = None,
) -> None:
    if font_file is None:
        font_file = get_chinese_font_path()

    # escape drawtext text
    def esc(t: str) -> str:
        t = (t or "").replace("\\", "\\\\")
        t = t.replace(":", "\\:")
        t = t.replace("'", "\\'")
        return t

    l1 = esc(title_line1.strip())
    l2 = esc(title_line2.strip())

    draw = []
    if l1:
        draw.append(
            "drawtext="
            f"fontfile='{font_file}':"
            f"text='{l1}':"
            f"fontsize={font_size}:"
            f"fontcolor={line1_color}:"
            f"bordercolor={line1_border}:"
            f"borderw={border_width}:"
            "x=(w-text_w)/2:"
            "y=(h-text_h)/1.4:"
            "shadowcolor=black@0.7:shadowx=5:shadowy=5"
        )
    if l2:
        draw.append(
            "drawtext="
            f"fontfile='{font_file}':"
            f"text='{l2}':"
            f"fontsize={font_size}:"
            f"fontcolor={line2_color}:"
            f"bordercolor={line2_border}:"
            f"borderw={border_width}:"
            "x=(w-text_w)/2:"
            "y=(h-text_h)/1.2:"
            "shadowcolor=black@0.7:shadowx=5:shadowy=5"
        )

    vf = ",".join(draw) if draw else "null"
    cmd = ["ffmpeg", "-y", "-i", str(image_path), "-vf", vf, str(output_path)]
    try:
        _run_ffmpeg(cmd)
    except Exception:
        # fallback: just copy
        import shutil
        output_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(image_path, output_path)


# =========================
# ✅ NEW: Intro (5 pics) only during narration, then fade into main mp4
# =========================
def build_intro_slideshow_then_video(
    slide_paths: List[Path],
    narration_path: Path,
    narration_text: str,
    main_video_path: Path,
    output_video_path: Path,
    narration_duration_sec: float,
    transition_sec: float = 2.0,
    width: int = 1280,
    height: int = 720,
    out_fps: int = 30,
    font_name: Optional[str] = None,  # leave None to avoid font issues; libass will default
):
    """
    Structure:
      Intro slideshow (5 images) for the duration of narration, then xfade into the user-provided main mp4.

    Audio:
      narration acrossfade into main video's audio if present,
      otherwise acrossfade into silence.

    Subtitles:
      narration only (during intro)
    """
    if len(slide_paths) != 5:
        raise ValueError("需要恰好5张图片")

    if narration_duration_sec <= 0:
        raise ValueError("旁白时长异常")

    # clamp transition
    transition_sec = float(max(0.5, min(transition_sec, narration_duration_sec / 3.0)))

    # total_intro = 5*seg - 4*transition == narration_duration
    seg = (narration_duration_sec + 4 * transition_sec) / 5.0
    step = seg - transition_sec
    if seg <= transition_sec * 1.05:
        raise ValueError("旁白太短无法做过渡：请降低过渡时长或增加旁白长度")

    # narration srt
    temp_dir = Path("temp_subtitles")
    temp_dir.mkdir(exist_ok=True)
    narration_srt = temp_dir / "narration.srt"
    create_srt_from_text(narration_text, narration_duration_sec, narration_srt)

    # main audio presence
    main_has_audio = _has_audio_stream(main_video_path)
    main_dur = probe_duration_seconds(main_video_path)

    # inputs:
    # 0..4 images (looped), 5 narration audio, 6 main video, optional 7 silence audio
    inputs: List[str] = []
    for p in slide_paths:
        inputs += ["-loop", "1", "-t", f"{seg}", "-i", str(p)]
    inputs += ["-i", str(narration_path)]
    inputs += ["-i", str(main_video_path)]

    if not main_has_audio:
        silence_len = main_dur + narration_duration_sec + 10.0
        inputs += ["-f", "lavfi", "-t", f"{silence_len}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]

    fc: List[str] = []

    # slides
    for i in range(5):
        fc.append(
            f"[{i}:v]"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,"
            f"fps={out_fps},format=rgba"
            f"[v{i}]"
        )

    # slideshow xfade chain
    fc.append(f"[v0][v1]xfade=transition=fade:duration={transition_sec}:offset={step}[x1]")
    fc.append(f"[x1][v2]xfade=transition=fade:duration={transition_sec}:offset={step*2}[x2]")
    fc.append(f"[x2][v3]xfade=transition=fade:duration={transition_sec}:offset={step*3}[x3]")
    fc.append(f"[x3][v4]xfade=transition=fade:duration={transition_sec}:offset={step*4}[vintro]")

    # main video
    fc.append(
        f"[6:v]"
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,"
        f"fps={out_fps},format=rgba"
        f"[vmain]"
    )

    # intro -> main at end of narration
    offset_intro_to_main = max(narration_duration_sec - transition_sec, 0.0)
    fc.append(
        f"[vintro][vmain]"
        f"xfade=transition=fade:duration={transition_sec}:offset={offset_intro_to_main}"
        f"[vbase]"
    )

    # subtitles (narration only)
    srt_esc = _escape_for_subtitles_filter(narration_srt)
    if font_name:
        style = (
            f"FontName={font_name},"
            "FontSize=36,"
            "PrimaryColour=&H00FFFFFF,"
            "OutlineColour=&H00000000,"
            "BorderStyle=1,Outline=2,Shadow=2,"
            "Alignment=2,MarginV=30"
        )
    else:
        style = (
            "FontSize=36,"
            "PrimaryColour=&H00FFFFFF,"
            "OutlineColour=&H00000000,"
            "BorderStyle=1,Outline=2,Shadow=2,"
            "Alignment=2,MarginV=30"
        )

    fc.append(
        f"[vbase]subtitles='{srt_esc}':charenc=UTF-8:force_style='{style}'[vout]"
    )

    # audio: narration
    fc.append("[5:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[narr]")

    # audio: main or silence
    if main_has_audio:
        fc.append("[6:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[ma]")
    else:
        fc.append("[7:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[ma]")

    # crossfade narration -> main audio
    fc.append(f"[narr][ma]acrossfade=d={transition_sec}:c1=tri:c2=tri[aout]")

    filter_complex = ";".join(fc)

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-r", str(out_fps),
        "-preset", "medium",
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",
        str(output_video_path),
    ]

    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(cmd)
    print(f"✓ 视频已生成: {output_video_path}")


# =========================
# YouTube upload (optional)
# =========================
def _get_youtube_client():
    if build is None or InstalledAppFlow is None or Credentials is None:
        raise RuntimeError("YouTube libraries not installed. Install google-api-python-client google-auth-oauthlib")

    creds = None
    if Path(TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRETS_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        Path(TOKEN_FILE).write_text(creds.to_json(), encoding="utf-8")

    return build("youtube", "v3", credentials=creds)


def youtube_upload_video(video_path: Path, title: str, description: str, privacy_status: str = "unlisted") -> str:
    youtube = _get_youtube_client()

    req = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title, "description": description},
            "status": {"privacyStatus": privacy_status},
        },
        media_body=MediaFileUpload(str(video_path), chunksize=-1, resumable=True),
    )

    resp = None
    while resp is None:
        status, resp = req.next_chunk()
    return resp["id"]


def youtube_set_thumbnail(video_id: str, thumbnail_path: Path) -> None:
    youtube = _get_youtube_client()
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(thumbnail_path))
    ).execute()
