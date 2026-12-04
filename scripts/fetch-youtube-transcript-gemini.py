#!/usr/bin/env python3
"""Transcribe one public YouTube video with Gemini and save timestamped text to Supabase."""

import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_MODEL = "gemini-3.6-flash"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY")
MAX_TRANSCRIPT_CHARS = 1_500_000
REQUEST_TIMEOUT_SECONDS = 600

TRANSCRIPT_PROMPT = """
請完整轉錄這支 YouTube 影片中的所有可辨識口語內容，輸出繁體中文（台灣用語）。
這是一份逐字稿，不是摘要、心得或投資觀點整理。

要求：
1. 依照影片實際播放順序，盡可能完整保留講者原意與原句，不要自行改寫、濃縮或補充。
2. 每個 segments 項目代表一段連續發言，timestamp 填該段開始時間，格式為 MM:SS；超過一小時可用 HH:MM:SS。
3. 影片中原本就是英文的專有名詞、公司名稱、股票代號及技術名詞可保留原文。
4. 聽不清楚的片段請標示「[聽不清楚]」，不要猜測或捏造。
5. 不要把背景音樂、片頭音效或畫面字幕當成口語內容。
6. 不要只輸出摘要；請盡可能涵蓋整支影片，直到影片結尾。
7. 若影片沒有可辨識的口語內容，segments 輸出空陣列。

只輸出符合指定 JSON schema 的資料，不要加 Markdown 程式碼框或其他說明。
"""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "timestamp": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["timestamp", "content"],
            },
        }
    },
    "required": ["segments"],
}


def request_json(url, method="GET", payload=None, headers=None, timeout=30):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail[:1200]}") from exc
    except URLError as exc:
        raise RuntimeError(f"Connection error: {exc.reason}") from exc


def supabase_request(table_path, method="GET", payload=None, prefer=None):
    if not SUPABASE_SECRET_KEY:
        raise RuntimeError("Missing SUPABASE_SECRET_KEY.")
    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Authorization": f"Bearer {SUPABASE_SECRET_KEY}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    return request_json(
        f"{SUPABASE_URL}/rest/v1/{table_path}",
        method=method,
        payload=payload,
        headers=headers,
    )


def set_video_status(video_uuid, status, error=None):
    payload = {"ingestion_status": status, "processing_error": error}
    supabase_request(
        f"videos?id=eq.{video_uuid}",
        method="PATCH",
        payload=payload,
        prefer="return=minimal",
    )


def extract_output_text(response):
    if isinstance(response, dict):
        direct = response.get("output_text")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()

        # Interactions REST responses may expose text under steps/content.
        texts = []

        def walk(value):
            if isinstance(value, dict):
                text_value = value.get("text")
                if isinstance(text_value, str) and text_value.strip():
                    texts.append(text_value.strip())
                for key, child in value.items():
                    if key != "text":
                        walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        if "steps" in response:
            walk(response["steps"])
        if texts:
            return texts[-1]
        if "output" in response:
            texts = []
            walk(response["output"])
            if texts:
                return texts[-1]
        if "candidates" in response:
            texts = []
            walk(response["candidates"])
            if texts:
                return texts[-1]
    raise RuntimeError("Gemini response did not contain readable output text.")


def parse_json_output(text):
    cleaned = text.strip()
    cleaned = re.sub(r"^\s*```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise RuntimeError("Gemini output was not valid JSON.")


def normalize_timestamp(value):
    value = str(value).strip()
    match = re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})", value)
    if not match:
        raise RuntimeError(f"Invalid timestamp returned by Gemini: {value[:40]}")
    hours, minutes, seconds = match.groups()
    minutes = int(minutes)
    seconds = int(seconds)
    if seconds > 59:
        raise RuntimeError(f"Invalid timestamp returned by Gemini: {value[:40]}")
    if hours is None:
        return f"{minutes:02d}:{seconds:02d}"
    return f"{int(hours):02d}:{minutes:02d}:{seconds:02d}"


def call_gemini(video_url):
    if not GEMINI_API_KEY:
        raise RuntimeError("Missing GEMINI_API_KEY. Add it as a GitHub Actions repository secret.")
    payload = {
        "model": GEMINI_MODEL,
        "input": [
            {"type": "video", "uri": video_url},
            {"type": "text", "text": TRANSCRIPT_PROMPT},
        ],
        "response_format": RESPONSE_SCHEMA,
    }
    headers = {
        "x-goog-api-key": GEMINI_API_KEY,
        "Content-Type": "application/json",
    }
    last_error = None
    for attempt in range(3):
        try:
            return request_json(
                GEMINI_ENDPOINT,
                method="POST",
                payload=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except RuntimeError as exc:
            last_error = exc
            message = str(exc)
            if not any(code in message for code in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")) or attempt == 2:
                raise
            time.sleep(10 * (attempt + 1))
    raise last_error


def main():
    video_id = sys.argv[1].strip() if len(sys.argv) > 1 else "7FXOUkCMzDQ"
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RuntimeError("Invalid YouTube video ID.")

    videos = supabase_request(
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
    existing = supabase_request(
        "transcripts?" + urlencode({
            "select": "id,status",
            "video_id": f"eq.{video_uuid}",
            "limit": "1",
        })
    )
    if existing and existing[0]["status"] == "completed":
        print(f"Transcript already completed for {video_id}; leaving it unchanged.")
        return

    supabase_request(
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
    set_video_status(video_uuid, "transcribing")

    try:
        print(f"Sending public YouTube URL to Gemini model {GEMINI_MODEL}: {video_id}")
        response = call_gemini(video["video_url"])
        output_text = extract_output_text(response)
        result = parse_json_output(output_text)
        segments = result.get("segments")
        if not isinstance(segments, list):
            raise RuntimeError("Gemini JSON did not contain a segments array.")

        lines = []
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            content = re.sub(r"\s+", " ", str(segment.get("content", ""))).strip()
            if not content:
                continue
            timestamp = normalize_timestamp(segment.get("timestamp", ""))
            lines.append(f"[{timestamp}] {content}")

        transcript_text = "\n".join(lines)
        if not transcript_text:
            raise RuntimeError("Gemini returned no speech segments for this video.")
        if len(transcript_text) > MAX_TRANSCRIPT_CHARS:
            raise RuntimeError(f"Transcript exceeds the safety limit of {MAX_TRANSCRIPT_CHARS} characters.")

        supabase_request(
            f"transcripts?video_id=eq.{video_uuid}",
            method="PATCH",
            payload={
                "status": "completed",
                "transcript_text": transcript_text,
                "language": "zh-TW",
                "transcription_source": f"gemini_api_youtube_url:{GEMINI_MODEL}",
                "error_message": None,
            },
            prefer="return=minimal",
        )
        set_video_status(video_uuid, "transcribed")
        print(
            f"Transcript saved: video={video_id}; language=zh-TW; "
            f"characters={len(transcript_text)}; segments={len(lines)}."
        )
    except Exception as exc:
        message = str(exc)[:1000]
        try:
            supabase_request(
                f"transcripts?video_id=eq.{video_uuid}",
                method="PATCH",
                payload={
                    "status": "failed",
                    "error_message": message,
                    "transcription_source": f"gemini_api_youtube_url:{GEMINI_MODEL}",
                },
                prefer="return=minimal",
            )
            set_video_status(video_uuid, "failed", message)
        except Exception as db_error:
            print(f"Additionally failed to save error status: {db_error}", file=sys.stderr)
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Gemini transcript pilot failed: {error}", file=sys.stderr)
        sys.exit(1)
