from datetime import date
from typing import Optional

from pydantic import BaseModel, field_validator


class Item(BaseModel):
    course: str
    title: str
    type: str                              # "assignment" | "exam" | "reading" | "quiz"
    due_date: Optional[date] = None
    relative_date: Optional[str] = None    # e.g. "Week 7", resolved later
    grade_weight: float = 0                # percent of final grade
    est_hours: float = 2
    topics: list[str] = []                 # chapters or weekly topics, from the syllabus only
    needs_review: bool = False

    # AI replies are messy: tolerate nulls, "15%" strings and bad dates instead
    # of throwing the whole row away (which used to lose its date and weight).
    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, v):
        v = str(v or "assignment").strip().lower()
        return v if v in {"assignment", "exam", "quiz", "reading"} else (
            "exam" if "exam" in v or "test" in v else "assignment"
        )

    @field_validator("grade_weight", "est_hours", mode="before")
    @classmethod
    def _number(cls, v, info):
        if v is None or v == "":
            return 0 if info.field_name == "grade_weight" else 2
        if isinstance(v, str):
            v = v.strip().rstrip("%").strip() or "0"
        try:
            return max(float(v), 0)
        except (TypeError, ValueError):
            return 0 if info.field_name == "grade_weight" else 2

    @field_validator("due_date", mode="before")
    @classmethod
    def _date(cls, v):
        if v in (None, "", "null", "TBA", "TBD"):
            return None
        if isinstance(v, str):
            try:
                return date.fromisoformat(v.strip()[:10])
            except ValueError:
                return None
        return v

    @field_validator("title", "course", mode="before")
    @classmethod
    def _text(cls, v):
        return str(v or "Untitled").strip()[:200] or "Untitled"


class PlanRequest(BaseModel):
    items: list[Item]
    start_date: date
    hours_per_day: float


class Task(BaseModel):
    day: date
    course: str
    title: str
    hours: float
    type: str = ""
    topics: list[str] = []