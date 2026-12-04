#!/usr/bin/env python3
"""Fetch one YouTube subtitle track and store its timestamped text in Supabase."""

import html
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from yt_dlp import YoutubeDL

SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co"
SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY")
LANGUAGE_PRIORITY = ["zh-Hant", "zh-TW", "zh-Hans", "zh", "en"]
MAX_TRANSCRIPT_CHARS = 1_500_000


def api_request(table_path, method="GET", payload=None, prefer=None):
    if not SECRET_KEY:
        raise RuntimeError("Missing SUPABASE_SECRET_KEY.")
    url = f"{SUPABASE_URL}/rest/v1/{table_path}"
    headers = {
        "apikey": SECRET_KEY,
        "Authorization": f"Bearer {SECRET_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase API {exc.code}: {detail[:800]}") from exc
    except URLError as exc:
        raise RuntimeError(f"Supabase connection error: {exc.reason}") from exc


def parse_vtt(path):
    raw = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    raw = raw.replace("\r", "\n")
    cues = []
    current_time = None
    current_lines = []

    def flush():
        nonlocal current_time, current_lines
        if current_time and current_lines:
            text = " ".join(line.strip() for line in current_lines if line.strip())
            text = re.sub(r"<[^>]+>", "", text)
            text = html.unescape(text)
            text = re.sub(r"\s+", " ", text).strip()
            if text and (not cues or cues[-1].split("] ", 1)[-1] != text):
                cues.append(f"[{current_time}] {text}")
        current_time = None
        current_lines = []

    for line in raw.split("\n"):
        line = line.strip()
        if not line or line.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            flush()
            continue
        if "-->" in line:
            flush()
            current_time = line
            continue
        if current_time and not re.fullmatch(r"\d+", line):
            current_lines.append(line)

    flush()
    return "\n".join(cues)


def update_transcript(video_uuid, payload):
    api_request(
        f"transcripts?video_id=eq.{video_uuid}",
        method="PATCH",
        payload=payload,
        prefer="return=minimal",
    )


def main():
    if len(sys.argv) > 1 and sys.argv[1].strip():
        video_id = sys.argv[1].strip()
    else:
        video_id = "7FXOUkCMzDQ"

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RuntimeError("Invalid YouTube video ID.")

    videos = api_request(
        "videos?" + urlencode({
            "select": "id,title,video_url,youtube_video_id",
            "youtube_video_id": f"eq.{video_id}",
            "limit": "1",
        })
    )
    if not videos:
        raise RuntimeError(f"Video {video_id} was not found in public.videos.")

    video = videos[0]
    video_uuid = video["id"]

    existing = api_request(
        "transcripts?" + urlencode({
            "select": "id,status",
            "video_id": f"eq.{video_uuid}",
            "limit": "1",
        })
    )
    if existing and existing[0]["status"] == "completed":
        print(f"Transcript already completed for {video_id}; leaving it unchanged.")
        return

    api_request(
        "transcripts?on_conflict=video_id",
        method="POST",
        payload={
            "video_id": video_uuid,
            "status": "processing",
            "transcript_text": None,
            "language": None,
            "transcription_source": None,
            "error_message": None,
        },
        prefer="resolution=merge-duplicates,return=minimal",
    )

    try:
        with tempfile.TemporaryDirectory(prefix="ivt-transcript-") as temp_dir:
            options = {
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": LANGUAGE_PRIORITY,
                "subtitlesformat": "vtt/best",
                "outtmpl": str(Path(temp_dir) / "%(id)s.%(ext)s"),
                "noplaylist": True,
                "quiet": True,
                "no_warnings": False,
                "js_runtimes": {"node": {}},
                "socket_timeout": 25,
                "retries": 2,
                "extractor_retries": 2,
            }
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(video["video_url"], download=True)

            downloaded = sorted(Path(temp_dir).glob(f"{video_id}.*.vtt"))
            if not downloaded:
                update_transcript(video_uuid, {
                    "status": "unavailable",
                    "transcript_text": None,
                    "language": None,
                    "transcription_source": "yt-dlp",
                    "error_message": "No supported subtitle track was available (zh-Hant, zh-TW, zh-Hans, zh, en).",
                })
                print(f"No supported subtitles available for {video_id}; status saved as unavailable.")
                return

            chosen_path = None
            chosen_language = None
            for language in LANGUAGE_PRIORITY:
                matches = [p for p in downloaded if p.name.endswith(f".{language}.vtt")]
                if matches:
                    chosen_path = matches[0]
                    chosen_language = language
                    break
            if chosen_path is None:
                chosen_path = downloaded[0]
                chosen_language = chosen_path.name[len(video_id) + 1:-4]

            transcript_text = parse_vtt(chosen_path)
            if not transcript_text:
                raise RuntimeError("A subtitle file was downloaded, but no readable timestamped cues were parsed.")
            if len(transcript_text) > MAX_TRANSCRIPT_CHARS:
                raise RuntimeError(f"Transcript exceeds the safety limit of {MAX_TRANSCRIPT_CHARS} characters.")

            manual_tracks = (info or {}).get("subtitles") or {}
            source_type = "youtube_manual_subtitles" if chosen_language in manual_tracks else "youtube_auto_subtitles"

            update_transcript(video_uuid, {
                "status": "completed",
                "transcript_text": transcript_text,
                "language": chosen_language,
                "transcription_source": f"{source_type}:{chosen_language}",
                "error_message": None,
            })

            print(
                f"Transcript saved: video={video_id}; language={chosen_language}; "
                f"source={source_type}; characters={len(transcript_text)}; "
                f"timestamped_cues={transcript_text.count(chr(10)) + 1}."
            )
    except Exception as exc:
        message = str(exc)[:1000]
        try:
            update_transcript(video_uuid, {
                "status": "failed",
                "error_message": message,
                "transcription_source": "yt-dlp",
            })
        except Exception as db_exc:
            print(f"Additionally failed to save error status: {db_exc}", file=sys.stderr)
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Transcript pilot failed: {error}", file=sys.stderr)
        sys.exit(1)
