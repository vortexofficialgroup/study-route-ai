import base64
import hashlib
import json
import os
import re
import time
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

import httpx
from dotenv import load_dotenv
from pydantic import ValidationError
from pypdf import PdfReader

from app.rules import extract_rows
from app.schemas import Item
from app.storage import writable_dir

load_dotenv()

# Shipped cache (read-only on serverless hosts) plus a writable one for new results
BUNDLED_CACHE = Path(__file__).resolve().parent.parent / "extract_cache"

PROMPT = """You extract deadlines from a university syllabus.
Return ONLY a JSON array, no other text and no markdown.
Each element must have exactly these keys:
  "title": string,
  "type": one of "assignment", "exam", "quiz", "reading",
  "due_date": "YYYY-MM-DD" or null,
  "relative_date": text like "Week 7" or null,
  "grade_weight": number (percent of final grade, 0 if unknown),
  "est_hours": number (your estimate of hours of work),
  "topics": array of up to 8 short strings
Rules:
- Use null when unknown. NEVER guess a date.
- "topics" must come ONLY from the syllabus text. For a reading, assignment or quiz, list the chapters or weekly topics it covers. For an exam or a final project, if the syllabus has a weekly schedule or topic list, list the main topics taught in the weeks before its date (for a final or cumulative exam, the main topics of the whole course). If the syllabus truly lists no topics anywhere, use an empty array. NEVER invent topics that are not in the syllabus text.
- If something repeats (for example homework due every second Friday), list each occurrence as its own element with its own date and the weight of one occurrence.
- If an item has a week number but no exact date, put the week in relative_date and leave due_date null.
- Include items with no date too (due_date null), such as class participation.

SYLLABUS TEXT:
<<TEXT>>
"""

OCR_PROMPT = (
    "Transcribe all the text in this document exactly as written, including "
    "tables, dates and percentages. Return plain text only, with no commentary."
)

def pdf_to_text(data: bytes) -> str:
    reader = PdfReader(BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages).strip()


def pptx_to_text(data: bytes) -> str:
    from pptx import Presentation

    prs = Presentation(BytesIO(data))
    parts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    parts.append(" | ".join(c.text for c in row.cells))
    return "\n".join(parts).strip()


def docx_to_text(data: bytes) -> str:
    """Read a Word file without extra libraries: it is a zip of XML."""
    import zipfile
    from xml.etree import ElementTree as ET

    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(BytesIO(data)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    lines = []
    for block in root.iter():
        if block.tag == ns + "p":
            text = "".join(t.text or "" for t in block.iter(ns + "t")).strip()
            if text:
                lines.append(text)
    return "\n".join(lines).strip()


SUPPORTED = (".pdf", ".pptx", ".docx", ".txt", ".md")


def file_to_text(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith(".pptx"):
        return pptx_to_text(data)
    if name.endswith(".docx"):
        return docx_to_text(data)
    if name.endswith((".txt", ".md")):
        return data.decode("utf-8", errors="replace").strip()
    if data[:5] != b"%PDF-":
        raise ValueError("Not a PDF file")
    return pdf_to_text(data)


def ai_configured() -> bool:
    return bool(os.getenv("LLM_API_KEY", "").strip())


def _post(url, **kwargs):
    """POST with short retries for temporary errors (busy or rate-limited servers)."""
    for attempt in range(3):
        r = httpx.post(url, **kwargs)
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
            time.sleep(2 * (attempt + 1))
            continue
        return r


def ocr_pdf(data: bytes) -> str:
    """Read a scanned PDF with Gemini's built-in document reading."""
    key = os.getenv("LLM_API_KEY", "").strip()
    if not key or os.getenv("LLM_PROVIDER", "anthropic").strip().lower() != "gemini":
        return ""
    fallbacks = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]
    models = [os.getenv("LLM_MODEL", "").strip() or "gemini-flash-latest"] + fallbacks
    body = {
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": "application/pdf",
                                 "data": base64.b64encode(data).decode()}},
                {"text": OCR_PROMPT},
            ]
        }]
    }
    r = None
    for i, m in enumerate(models):
        r = _post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
            headers={"x-goog-api-key": key},
            json=body,
            timeout=180,
        )
        if r.status_code in (400, 404, 429, 500, 502, 503, 504) and i < len(models) - 1:
            continue
        break
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()


def call_llm(prompt: str) -> str:
    key = os.getenv("LLM_API_KEY", "").strip()
    if not key:
        raise RuntimeError("LLM_API_KEY is not set")
    provider = os.getenv("LLM_PROVIDER", "anthropic").strip().lower()
    model = os.getenv("LLM_MODEL", "").strip()

    if provider == "anthropic":
        r = _post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model or "claude-sonnet-4-6",
                "max_tokens": 4000,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        r.raise_for_status()
        return r.json()["content"][0]["text"]

    if provider == "openai":
        r = _post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model or "gpt-4o-mini",
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    if provider == "gemini":
        fallbacks = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]
        models = [model or "gemini-flash-latest"] + fallbacks
        r = None
        for i, m in enumerate(models):
            r = _post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                headers={"x-goog-api-key": key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=120,
            )
            if r.status_code in (400, 404, 429, 500, 502, 503, 504) and i < len(models) - 1:
                continue  # try the next model
            break
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]

    raise ValueError(f"Unknown LLM_PROVIDER: {provider}")


def parse_json_array(text: str) -> list[dict]:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("No JSON array found")
    rows = json.loads(text[start : end + 1])
    if not isinstance(rows, list):
        raise ValueError("Expected a list")
    return rows


def resolve_relative(item: Item, term_start: date) -> Item:
    """Turn 'Week 7' into a real date and flag it for the student to check."""
    if item.due_date is None and item.relative_date:
        match = re.search(r"week\s*(\d+)", item.relative_date, re.IGNORECASE)
        if match:
            week = int(match.group(1))
            item.due_date = term_start + timedelta(weeks=week - 1)
            item.needs_review = True
    if item.due_date is None:
        item.needs_review = True
    return item


def _cache_key(text: str) -> str:
    # "v4|" versions the cache so old results without topics are not reused
    return hashlib.sha256(("v4|" + text[:40000]).encode()).hexdigest()[:24] + ".json"


def _read_cache(name: str):
    for folder in (writable_dir("extract_cache"), BUNDLED_CACHE):
        f = folder / name
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                pass
    return None


def _load_rows(text: str) -> list[dict]:
    """Return extracted rows from the AI, using the cache when this exact text was read before."""
    name = _cache_key(text)
    cached = _read_cache(name)
    if cached is not None:
        return cached

    prompt = PROMPT.replace("<<TEXT>>", text[:40000])
    rows = None
    for _attempt in range(2):  # try once, retry once
        try:
            rows = parse_json_array(call_llm(prompt))
            break
        except (ValueError, json.JSONDecodeError):
            continue
    if rows is None:
        raise ValueError("The AI response could not be read as valid JSON")

    try:
        (writable_dir("extract_cache") / name).write_text(json.dumps(rows), encoding="utf-8")
    except Exception:
        pass
    return rows


def _clean_topics(value) -> list[str]:
    """Keep topics only if they are a list of non-empty strings (max 8)."""
    if not isinstance(value, list):
        return []
    return [str(t).strip() for t in value if str(t).strip()][:8]


def _to_items(rows: list, course: str, term_start: date) -> list[Item]:
    items = []
    for row in rows:
        try:
            if isinstance(row, dict):
                row = {**row, "topics": _clean_topics(row.get("topics"))}
            item = Item(course=course, **row)
        except (ValidationError, TypeError):
            # One bad row must not break the whole sheet
            title = str(row.get("title", "Unknown item")) if isinstance(row, dict) else "Unknown item"
            item = Item(course=course, title=title, type="assignment", needs_review=True)
        items.append(resolve_relative(item, term_start))
    return items


def extract_items(text: str, course: str, term_start: date) -> list[Item]:
    """AI only. Raises if the AI is not configured or fails."""
    return _to_items(_load_rows(text), course, term_start)


def extract_with_fallback(text: str, course: str, term_start: date) -> tuple[list[Item], str, str]:
    """Try the AI first, then the rule-based reader.

    Returns (items, engine, note) where engine is "ai" or "rules" and note
    explains why the rules were used (empty when the AI worked).
    """
    note = ""
    if ai_configured():
        try:
            items = extract_items(text, course, term_start)
            if items:
                return items, "ai", ""
            note = "The AI found nothing, so the built-in reader was used."
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            reason = {
                400: "the AI service rejected the request (check LLM_MODEL)",
                401: "the AI key was rejected (check LLM_API_KEY)",
                403: "the AI key has no access to this model",
                404: "the AI model was not found (check LLM_MODEL)",
                429: "the AI service is rate-limited or out of quota",
            }.get(code, "the AI service is busy" if code >= 500 else "the AI service returned an error")
            note = f"AI error {code}: {reason}. Used the built-in reader instead."
        except httpx.HTTPError:
            note = "Could not reach the AI service. Used the built-in reader instead."
        except Exception:
            note = "The AI reply could not be read. Used the built-in reader instead."
    else:
        note = "No AI key is set on the server, so the built-in reader was used."

    items = _to_items(extract_rows(text, term_start), course, term_start)
    for it in items:
        if it.grade_weight == 0 or it.due_date is None:
            it.needs_review = True
    return items, "rules", note
