from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from app.extract import file_to_text, extract_with_fallback
from app.main import app
from app.rules import extract_rows, find_dates
from app.schemas import Item

START = date(2026, 10, 26)
SAMPLES = Path(__file__).resolve().parent.parent / "sample_syllabi"


def rows_for(name):
    return extract_rows(file_to_text(name, (SAMPLES / name).read_bytes()), START)


def test_table_with_real_dates():
    rows = {r["title"]: r for r in rows_for("MKT101_Introduction_to_Marketing.pdf")}
    assert rows["Quiz 1"]["due_date"] == "2026-11-06"
    assert rows["Final Exam"]["due_date"] == "2027-01-12"
    assert rows["Final Exam"]["grade_weight"] == 35
    assert len(rows) == 6


def test_table_with_week_numbers():
    rows = {r["title"]: r for r in rows_for("CS201_Data_Structures.pdf")}
    assert rows["Midterm Exam"]["relative_date"] == "Week 8"
    assert rows["Midterm Exam"]["grade_weight"] == 25
    assert len(rows) == 7


def test_prose_with_repeating_homework():
    rows = rows_for("STA110_Business_Statistics.pdf")
    hw = [r for r in rows if r["title"].startswith("Homework")]
    assert [r["due_date"] for r in hw] == ["2026-11-06", "2026-11-20", "2026-12-04", "2026-12-18"]
    assert all(r["grade_weight"] == 3 for r in hw)
    final = next(r for r in rows if r["title"].lower() == "final exam")
    assert final["due_date"] == "2027-01-14" and final["grade_weight"] == 28


def test_date_formats_and_year_rollover():
    found = [d for _, d in find_dates("Due 2026-12-01, Jan 5, 14th February and 3/20/2027", START)]
    assert found == [date(2026, 12, 1), date(2027, 1, 5), date(2027, 2, 14), date(2027, 3, 20)]


def test_fallback_without_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    items, engine, note = extract_with_fallback("Essay 1 due 20 November 2026, worth 15%.\n" * 3, "ENG", START)
    assert engine == "rules" and "No AI key" in note
    assert items[0].due_date == date(2026, 11, 20)


def test_messy_ai_values_do_not_drop_the_row():
    it = Item(course="C", title="Lab", type="Lab report", due_date="2026-11-09T00:00", grade_weight="5%", est_hours=None)
    assert (it.type, it.due_date, it.grade_weight, it.est_hours) == ("assignment", date(2026, 11, 9), 5, 2)


def test_api_works_with_and_without_prefix(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = TestClient(app)
    assert client.get("/health").json()["ok"]
    assert client.get("/api/health").json()["ai"] is False
    pdf = (SAMPLES / "MKT101_Introduction_to_Marketing.pdf").read_bytes()
    r = client.post(
        "/api/extract",
        files=[("files", ("MKT101_Introduction_to_Marketing.pdf", pdf, "application/pdf"))],
        data={"start_date": "2026-10-26", "text": "Lab 1 due Week 3 (5%)", "text_name": "Bio"},
    )
    body = r.json()
    assert r.status_code == 200, body
    assert len(body["items"]) == 7
    assert {i["course"] for i in body["items"]} == {"MKT101 Introduction to Marketing", "Bio"}
    assert body["errors"] == []


def test_bad_file_gives_clear_error():
    client = TestClient(app)
    r = client.post(
        "/api/extract",
        files=[("files", ("notes.pdf", b"not a pdf at all", "application/pdf"))],
        data={"start_date": "2026-10-26"},
    )
    assert r.status_code == 200
    assert "could not open" in r.json()["errors"][0]


def test_quiz_without_ai_still_has_questions(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = TestClient(app)
    today = [{"day": "2026-11-30", "course": "CS201", "title": "Midterm Exam", "hours": 1.5, "type": "exam", "topics": ["Trees", "Recursion"]},
             {"day": "2026-11-30", "course": "MKT101", "title": "Quiz 1", "hours": 0.5, "type": "quiz", "topics": []}]
    other = [{"day": "2026-12-01", "course": "MKT101", "title": "Case Study", "hours": 1, "topics": ["Branding", "Segmentation"]}]
    data = client.post("/api/quiz", json={"tasks": today, "context": other}).json()
    assert data["source"] == "plan" and "2 tasks" in data["briefing"]
    assert len(data["questions"]) == 3
    for q in data["questions"]:
        assert len(set(q["options"])) == 4
        assert 0 <= q["answer_index"] <= 3
    assert data["questions"][0]["options"][data["questions"][0]["answer_index"]] == "Trees"


def test_quiz_skips_ambiguous_most_time_question(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    tie = [{"day": "2026-11-30", "course": "A", "title": "Essay", "hours": 1, "topics": []},
           {"day": "2026-11-30", "course": "B", "title": "Exam", "hours": 1, "topics": []}]
    qs = TestClient(app).post("/api/quiz", json={"tasks": tie}).json()["questions"]
    assert all("most study time" not in q["question"] for q in qs)
