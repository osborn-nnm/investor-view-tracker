#!/usr/bin/env python3
"""Transcribe one public YouTube video with Gemini and save timestamped text to Supabase."""

import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co"
GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_ENDPOINT = (
    f"https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY")
MAX_TRANSCRIPT_CHARS = 1_500_000
REQUEST_TIMEOUT_SECONDS = 600

TRANSCRIPT_PROMPT = """
請完整轉錄這支 YouTube 影片中的所有可辨識口語內容，使用繁體中文（台灣用語）。
這是一份逐字稿，不是摘要、心得或投資觀點整理。

要求：
1. 依影片實際播放順序，盡可能完整保留講者原意與原句，不要自行改寫、濃縮或補充。
2. 每一行是一段連續發言，格式為 [MM:SS] 發言內容；超過一小時使用 [HH:MM:SS]。
3. 時間戳必須對應影片實際播放位置，不可自行平均分配或猜測。
4. 影片中原本就是英文的專有名詞、公司名稱、股票代號及技術名詞可保留原文。
5. 聽不清楚的片段請標示「[聽不清楚]」，不要猜測或捏造。
6. 不要把背景音樂、片頭音效或畫面字幕當成口語內容。
7. 請涵蓋整支影片直到結尾，不要只輸出前段或摘要。
8. 若影片沒有可辨識的口語內容，transcript 輸出空字串。

只輸出符合指定 JSON schema 的資料，不要加 Markdown 程式碼框或其他說明。
"""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "transcript": {"type": "STRING"},
    },
    "required": ["transcript"],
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


def update_video_status(video_uuid, status, error_message=None):
    payload = {
        "ingestion_status": status,
        "processing_error": error_message,
    }
    supabase_request(
        f"videos?id=eq.{video_uuid}",
        method="PATCH",
        payload=payload,
        prefer="return=minimal",
    )
    print(f"Video ingestion status updated: {status}.")


def extract_output_text(response):
    candidates = response.get("candidates") or []
    if not candidates:
        prompt_feedback = response.get("promptFeedback") or {}
        reason = prompt_feedback.get("blockReason")
        raise RuntimeError(f"Gemini returned no candidates. Block reason: {reason or 'not provided'}")
    candidate = candidates[0]
    finish_reason = candidate.get("finishReason")
    parts = ((candidate.get("content") or {}).get("parts") or [])
    text_parts = [part.get("text", "") for part in parts if isinstance(part, dict)]
    output = "".join(text_parts).strip()
    if not output:
        raise RuntimeError(f"Gemini returned empty text. Finish reason: {finish_reason or 'not provided'}")
    if finish_reason == "MAX_TOKENS":
        raise RuntimeError("Gemini output reached the token limit; transcript may be incomplete.")
    return output


def call_gemini(video_url):
    if not GEMINI_API_KEY:
        raise RuntimeError("Missing GEMINI_API_KEY. Add it as a GitHub Actions repository secret.")

    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": TRANSCRIPT_PROMPT},
                {"file_data": {"file_uri": video_url}},
            ],
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
        },
    }
    headers = {
        "x-goog-api-key": GEMINI_API_KEY,
        "Content-Type": "application/json",
    }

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
            message = str(exc)
            retryable = any(
                marker in message
                for marker in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")
            )
            if not retryable or attempt == 2:
                raise
            wait_seconds = 10 * (attempt + 1)
            print(f"Gemini temporary error; retrying in {wait_seconds}s (attempt {attempt + 2}/3).")
            time.sleep(wait_seconds)


def main():
    video_id = sys.argv[1].strip() if len(sys.argv) > 1 else "7FXOUkCMzDQ"
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RuntimeError("Invalid YouTube video ID.")

    videos = supabase_request(
        "videos?" + urlencode({
            "select": "id,title,video_url,youtube_video_id,ingestion_status",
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
        # Repair a stale video status if a prior run saved the transcript but
        # stopped before synchronizing the videos row.
        if video["ingestion_status"] != "transcribed":
            update_video_status(video_uuid, "transcribed")
        print(f"Transcript already completed for {video_id}; leaving transcript unchanged.")
        return

    try:
        # Keep the parent video row and transcript row in sync while work is active.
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
        update_video_status(video_uuid, "transcribing")

        print(f"Sending public YouTube URL to Gemini model {GEMINI_MODEL}: {video_id}")
        response = call_gemini(video["video_url"])
        output_text = extract_output_text(response)
        result = json.loads(output_text)
        transcript_text = str(result.get("transcript", "")).strip()

        if not transcript_text:
            raise RuntimeError("Gemini returned an empty transcript.")
        if len(transcript_text) > MAX_TRANSCRIPT_CHARS:
            raise RuntimeError(
                f"Transcript exceeds the safety limit of {MAX_TRANSCRIPT_CHARS} characters."
            )

        timestamp_lines = [
            line for line in transcript_text.splitlines()
            if re.match(r"^\[(?:\d{2,3}:)?\d{2}:\d{2}\]\s*\S", line)
        ]
        if not timestamp_lines:
            raise RuntimeError("Gemini output contains no correctly formatted timestamped lines.")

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
        print(
            f"Transcript saved: video={video_id}; language=zh-TW; "
            f"characters={len(transcript_text)}; timestamped_lines={len(timestamp_lines)}."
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
        except Exception as db_error:
            print(f"Additionally failed to save transcript error status: {db_error}", file=sys.stderr)
        try:
            update_video_status(video_uuid, "failed", message)
        except Exception as db_error:
            print(f"Additionally failed to save video error status: {db_error}", file=sys.stderr)
        raise

    # Do this after the transcript is safely marked completed. If this status
    # update fails, a later rerun will repair it without retranscribing.
    update_video_status(video_uuid, "transcribed")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Gemini transcript pilot failed: {error}", file=sys.stderr)
        sys.exit(1)
