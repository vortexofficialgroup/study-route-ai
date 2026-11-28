import asyncio
import os
from datetime import date
from pathlib import Path

import httpx
from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.extract import SUPPORTED, ai_configured, extract_with_fallback, file_to_text, ocr_pdf
from app.ics import tasks_to_ics
from app.quiz import make_quiz
from app.scheduler import build_plan
from app.schemas import PlanRequest, Task
from app.tts import speak

MAX_FILE_MB = 4  # Vercel functions reject request bodies above 4.5 MB
MAX_TEXT_CHARS = 200_000

app = FastAPI(title="Study Route AI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        o.strip()
        for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if o.strip()
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routes live under both "/" (local dev) and "/api" (Vercel rewrites /api/* to
# this service and may keep the prefix), so the same build works in both places.
api = APIRouter()


@api.get("/health")
def health():
    return {
        "ok": True,
        "ai": ai_configured(),
        "provider": os.getenv("LLM_PROVIDER", "anthropic").strip().lower() if ai_configured() else None,
        "voice": bool(os.getenv("SMALLEST_API_KEY", "").strip()),
        "formats": list(SUPPORTED),
    }


def _course_name(filename: str) -> str:
    return Path(filename).stem.replace("_", " ").strip() or "Course"


def _read_one(filename: str, data: bytes, start_date: date) -> dict:
    """Turn one uploaded file into items. Never raises: problems become messages."""
    out = {"file": filename, "items": [], "error": None, "engine": None, "note": ""}
    if not filename.lower().endswith(SUPPORTED):
        out["error"] = f"{filename}: unsupported file type. Use PDF, PowerPoint (.pptx), Word (.docx) or text."
        return out
    if len(data) > MAX_FILE_MB * 1024 * 1024:
        out["error"] = f"{filename}: file is larger than {MAX_FILE_MB} MB. Export a smaller PDF or paste the text instead."
        return out
    try:
        text = file_to_text(filename, data)
    except Exception:
        out["error"] = f"{filename}: could not open this file. It may be damaged, password-protected, or not really a {Path(filename).suffix} file."
        return out

    if len(text.strip()) < 50 and filename.lower().endswith(".pdf"):
        try:
            text = ocr_pdf(data)  # scanned PDF: read it with Gemini
        except Exception:
            text = ""
    if not text or len(text.strip()) < 50:
        out["error"] = (
            f"{filename}: no readable text. It looks like a scanned PDF (pictures of pages). "
            "Try a text-based PDF, or copy the text and use “Paste text” instead."
        )
        return out
    return _read_text(filename, text, start_date, out)


def _read_text(label: str, text: str, start_date: date, out: dict | None = None) -> dict:
    out = out or {"file": label, "items": [], "error": None, "engine": None, "note": ""}
    items, engine, note = extract_with_fallback(text[:MAX_TEXT_CHARS], _course_name(label), start_date)
    out["engine"], out["note"] = engine, note
    if not items:
        out["error"] = (
            f"{label}: no deadlines or assessments were found. "
            "Check that this is a syllabus with dates, weeks or grade weights."
        )
        return out
    out["items"] = [i.model_dump(mode="json") for i in items]
    return out


def _merge(results: list[dict]) -> dict:
    items, errors, notes, engines = [], [], [], {}
    for r in results:
        items.extend(r["items"])
        if r["error"]:
            errors.append(r["error"])
        if r["note"] and r["items"]:
            notes.append(f"{r['file']}: {r['note']}")
        if r["engine"]:
            engines[r["file"]] = r["engine"]
    return {"items": items, "errors": errors, "notes": notes, "engines": engines}


@api.post("/extract")
async def extract(
    files: list[UploadFile] = File(default=[]),
    start_date: date = Form(...),
    text: str = Form(default=""),
    text_name: str = Form(default="Pasted syllabus"),
):
    if not files and not text.strip():
        raise HTTPException(400, "Upload at least one file or paste some text.")
    jobs = []
    for f in files:
        data = await f.read()
        jobs.append(asyncio.to_thread(_read_one, f.filename or "file", data, start_date))
    if text.strip():
        jobs.append(asyncio.to_thread(_read_text, text_name.strip() or "Pasted syllabus", text, start_date))
    # Files are read in parallel, so three syllabi take about as long as one
    results = await asyncio.gather(*jobs)
    return _merge(results)


@api.post("/plan")
def plan(req: PlanRequest):
    if req.hours_per_day <= 0:
        raise HTTPException(400, "Study hours per day must be more than 0.")
    return build_plan(req.items, req.start_date, req.hours_per_day)


@api.post("/export.ics")
def export_ics(req: PlanRequest):
    result = build_plan(req.items, req.start_date, req.hours_per_day)
    tasks = [Task(**t) for t in result["tasks"]]
    return Response(
        content=tasks_to_ics(tasks),
        media_type="text/calendar",
        headers={"Content-Disposition": "attachment; filename=study-plan.ics"},
    )


class QuizRequest(BaseModel):
    tasks: list[Task]
    context: list[Task] = []  # the rest of the plan, used for answer options


class SpeakRequest(BaseModel):
    text: str


@api.post("/quiz")
def quiz(req: QuizRequest):
    return make_quiz(
        [t.model_dump(mode="json") for t in req.tasks],
        [t.model_dump(mode="json") for t in req.context[:200]],
    )


@api.post("/audio")
def audio(req: SpeakRequest):
    try:
        path = speak(req.text[:2000])
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"Voice service error {e.response.status_code}")
    except Exception as e:
        raise HTTPException(503, f"Voice unavailable: {e}")
    return FileResponse(path, media_type="audio/wav")


app.include_router(api)
app.include_router(api, prefix="/api")
