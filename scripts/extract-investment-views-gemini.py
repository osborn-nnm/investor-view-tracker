#!/usr/bin/env python3
"""Extract explicit market views from one completed transcript and save them for human review."""

import json
import os
import re
import sys
from datetime import datetime, time as dt_time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co"
GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_ENDPOINT = (
    f"https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_SECRET_KEY = os.environ.get("SUPABASE_SECRET_KEY")
MAX_OUTPUT_VIEWS = 100
REQUEST_TIMEOUT_SECONDS = 600
TAIPEI = ZoneInfo("Asia/Taipei")


EXTRACTION_PROMPT = """
你是嚴謹的投資研究資料整理員。你的任務是從影片逐字稿中，抽取講者「明確表達」的市場觀點，不是寫摘要，也不是替講者推論。

核心規則：
1. 只抽取講者本人明確表達的市場方向、預期或操作建議。主持人提問、引用他人看法、新聞轉述、假設性舉例，不可當成講者自己的觀點。
2. 同一支影片若談到不同市場／標的，或對同一市場有可分開辨識的不同觀點，必須拆成不同紀錄。
3. 不要因為語氣樂觀／悲觀就推斷方向。只有明確看多、看空或中性／區間看法才建立紀錄；沒有明確方向的純評論不要建立紀錄。
4. direction 僅能是 bullish、bearish、neutral。neutral 只用於講者明確表示中性、區間震盪或多空均衡；不能用來代表你看不懂。
5. view_summary 用繁體中文簡潔忠實描述觀點，保留重要條件與講者明確提出的操作建議，不要添加自己的解讀。
6. evidence_quote 必須是逐字稿中連續、可搜尋的原文，不可改寫或拼接；長度以足以支持該觀點為準。
7. evidence_timestamp 必須使用 evidence_quote 開始位置附近逐字稿行首的時間戳，格式 MM:SS 或 HH:MM:SS。不可猜測時間。
8. market_name 寫明確市場或標的，例如台股、美股、台積電、AI 半導體、比特幣；若講者談的是整體市場，寫最貼近原意的名稱。market_code 只有在逐字稿明確出現代號時才填，否則留空。
9. forecast_horizon_text 優先保留講者原本期限用語。若完全沒有明確期限，留空，不可自行補期限。
10. forecast_end_date 只有在講者明確給出日期，或可由發表日期加上明確期限（例如「兩週內」「到明年第一季」）可靠計算時才填 YYYY-MM-DD。模糊期限（例如「之後」「中長期」「未來一陣子」）留空。
11. forecast_conditions 記錄條件式預測的觸發條件；沒有則留空。
12. confidence_percent 只有講者明確表達信心程度或數字機率時才填 0 到 100 的數字；沒有明確表達就留空。不要從語氣推估。
13. evaluable 只有在市場／標的、方向及可辨識的評估期限或可驗證條件足夠明確時才 true。否則 false，並在 evaluability_reason 說明缺少什麼。
14. 不要將一般宏觀評論、新聞資訊、知識解說自動變成預測。若沒有符合條件的明確觀點，views 回傳空陣列。
15. 只依據提供的逐字稿。逐字稿錯字或內容不完整時，不要自行修補成確定事實。
16. 請使用繁體中文（台灣用語）。只輸出符合 JSON schema 的資料，不要加 Markdown 或額外說明。

影片標題：{title}
影片發布時間（台灣時間）：{published_at}
"""


RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "views": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "market_name": {"type": "STRING"},
                    "market_code": {"type": "STRING"},
                    "direction": {
                        "type": "STRING",
                        "enum": ["bullish", "bearish", "neutral"],
                    },
                    "view_summary": {"type": "STRING"},
                    "evidence_quote": {"type": "STRING"},
                    "evidence_timestamp": {"type": "STRING"},
                    "forecast_horizon_text": {"type": "STRING"},
                    "forecast_end_date": {"type": "STRING"},
                    "forecast_conditions": {"type": "STRING"},
                    "confidence_percent": {"type": "STRING"},
                    "evaluable": {"type": "BOOLEAN"},
                    "evaluability_reason": {"type": "STRING"},
                },
                "required": [
                    "market_name",
                    "market_code",
                    "direction",
                    "view_summary",
                    "evidence_quote",
                    "evidence_timestamp",
                    "forecast_horizon_text",
                    "forecast_end_date",
                    "forecast_conditions",
                    "confidence_percent",
                    "evaluable",
                    "evaluability_reason",
                ],
            },
        }
    },
    "required": ["views"],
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
    supabase_request(
        f"videos?id=eq.{video_uuid}",
        method="PATCH",
        payload={"ingestion_status": status, "processing_error": error_message},
        prefer="return=minimal",
    )
    print(f"Video ingestion status updated: {status}.")


def extract_output_text(response):
    candidates = response.get("candidates") or []
    if not candidates:
        feedback = response.get("promptFeedback") or {}
        raise RuntimeError(
            f"Gemini returned no candidates. Block reason: {feedback.get('blockReason') or 'not provided'}"
        )
    candidate = candidates[0]
    parts = ((candidate.get("content") or {}).get("parts") or [])
    output = "".join(part.get("text", "") for part in parts if isinstance(part, dict)).strip()
    if not output:
        raise RuntimeError(
            f"Gemini returned empty text. Finish reason: {candidate.get('finishReason') or 'not provided'}"
        )
    if candidate.get("finishReason") == "MAX_TOKENS":
        raise RuntimeError("Gemini output reached the token limit; extraction may be incomplete.")
    return output


def call_gemini(title, published_at, transcript_text):
    if not GEMINI_API_KEY:
        raise RuntimeError("Missing GEMINI_API_KEY.")
    published_local = datetime.fromisoformat(published_at.replace("Z", "+00:00")).astimezone(TAIPEI)
    prompt = EXTRACTION_PROMPT.format(
        title=title,
        published_at=published_local.strftime("%Y-%m-%d %H:%M:%S %Z"),
    )
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": prompt},
                {"text": "以下是完整逐字稿：\n\n" + transcript_text},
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
            import time
            time.sleep(wait_seconds)


def parse_timestamp(value):
    match = re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})", (value or "").strip())
    if not match:
        raise RuntimeError(f"Invalid evidence timestamp: {value!r}")
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    if minutes > 59 or seconds > 59:
        raise RuntimeError(f"Invalid evidence timestamp: {value!r}")
    return hours * 3600 + minutes * 60 + seconds


def parse_confidence(value):
    text = (value or "").strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)\s*%?", text)
    if not match:
        return None
    number = float(match.group(1))
    if not 0 <= number <= 100:
        return None
    return number


def normalize_view(item, published_at):
    required_text = ("market_name", "view_summary", "evidence_quote", "evidence_timestamp")
    for key in required_text:
        if not str(item.get(key, "")).strip():
            raise RuntimeError(f"Gemini returned a view with empty required field: {key}")

    direction = item.get("direction")
    if direction not in ("bullish", "bearish", "neutral"):
        raise RuntimeError(f"Gemini returned an invalid direction: {direction!r}")

    quote = str(item["evidence_quote"]).strip()
    if len(quote) > 1200:
        raise RuntimeError("Evidence quote exceeds 1200 characters; refusing oversized extraction.")
    start_seconds = parse_timestamp(item["evidence_timestamp"])

    forecast_end_at = None
    forecast_end_date = str(item.get("forecast_end_date", "")).strip()
    if forecast_end_date:
        try:
            parsed_date = datetime.strptime(forecast_end_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise RuntimeError(f"Invalid forecast_end_date: {forecast_end_date!r}") from exc
        forecast_end_at = datetime.combine(
            parsed_date, dt_time(23, 59, 59), tzinfo=TAIPEI
        ).isoformat()

    horizon_text = str(item.get("forecast_horizon_text", "")).strip() or None
    forecast_start_at = published_at if horizon_text or forecast_end_at else None

    return {
        "market_name": str(item["market_name"]).strip(),
        "market_code": str(item.get("market_code", "")).strip() or None,
        "direction": direction,
        "view_summary": str(item["view_summary"]).strip(),
        "evidence_quote": quote,
        "evidence_start_seconds": start_seconds,
        "evidence_end_seconds": None,
        "forecast_horizon_text": horizon_text,
        "forecast_start_at": forecast_start_at,
        "forecast_end_at": forecast_end_at,
        "forecast_conditions": str(item.get("forecast_conditions", "")).strip() or None,
        "confidence": parse_confidence(item.get("confidence_percent")),
        "evaluable": bool(item.get("evaluable", False)),
        "extraction_status": "needs_review",
    }


def main():
    video_id = sys.argv[1].strip() if len(sys.argv) > 1 else "7FXOUkCMzDQ"
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RuntimeError("Invalid YouTube video ID.")

    videos = supabase_request(
        "videos?" + urlencode({
            "select": "id,title,published_at,video_url,youtube_video_id,ingestion_status",
            "youtube_video_id": f"eq.{video_id}",
            "limit": "1",
        })
    )
    if not videos:
        raise RuntimeError(f"Video {video_id} was not found in public.videos.")
    video = videos[0]
    video_uuid = video["id"]

    existing_views = supabase_request(
        "investment_views?" + urlencode({
            "select": "id",
            "video_id": f"eq.{video_uuid}",
            "limit": "1",
        })
    )
    if existing_views or video["ingestion_status"] == "completed":
        print(f"Extraction already exists or is completed for {video_id}; skipping to avoid duplicates.")
        return

    transcripts = supabase_request(
        "transcripts?" + urlencode({
            "select": "transcript_text,status",
            "video_id": f"eq.{video_uuid}",
            "status": "eq.completed",
            "limit": "1",
        })
    )
    if not transcripts or not transcripts[0].get("transcript_text"):
        raise RuntimeError(f"No completed transcript is available for {video_id}.")

    transcript_text = transcripts[0]["transcript_text"]
    update_video_status(video_uuid, "analyzing", None)
    try:
        print(
            f"Extracting market views with {GEMINI_MODEL}: video={video_id}; "
            f"transcript_chars={len(transcript_text)}."
        )
        response = call_gemini(video["title"], video["published_at"], transcript_text)
        result = json.loads(extract_output_text(response))
        items = result.get("views")
        if not isinstance(items, list):
            raise RuntimeError("Gemini response does not contain a views array.")
        if len(items) > MAX_OUTPUT_VIEWS:
            raise RuntimeError(f"Gemini returned more than {MAX_OUTPUT_VIEWS} views; refusing write.")

        rows = [normalize_view(item, video["published_at"]) for item in items]
        if rows:
            supabase_request(
                "investment_views",
                method="POST",
                payload=[{"video_id": video_uuid, **row} for row in rows],
                prefer="return=minimal",
            )
        update_video_status(video_uuid, "completed", None)
        print(
            f"Extraction completed: video={video_id}; views_found={len(rows)}; "
            f"status=needs_review (not publicly displayed until approved)."
        )
    except Exception as exc:
        message = str(exc)[:1000]
        try:
            update_video_status(video_uuid, "failed", message)
        except Exception as db_error:
            print(f"Additionally failed to save video error status: {db_error}", file=sys.stderr)
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Investment view extraction failed: {error}", file=sys.stderr)
        sys.exit(1)
