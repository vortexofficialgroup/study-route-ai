"""Rule-based deadline finder.

Used when no AI key is configured or when the AI service fails, so an upload
never comes back empty just because the AI is down. It reads table rows
("Quiz 1 / 6 November 2026 / 5%") and sentences ("The midterm takes place on
December 3, 2026 and counts for 30%") and only reports dates that are written
in the text. It never invents a date.
"""

import re
from datetime import date

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"

DATE_PATTERNS = [
    # 2026-11-06
    (re.compile(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b"), "ymd"),
    # November 6, 2026 / Nov 6 / Nov. 6th
    (re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d\d))?\b", re.I), "mdy"),
    # 6 November 2026 / 6th Nov
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"(?:,?\s+(20\d\d))?\b", re.I), "dmy"),
    # 11/06/2026 or 6/11/26
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d\d|\d\d)\b"), "slash"),
]
WEEK_RE = re.compile(r"\b(?:week|wk)\.?\s*(\d{1,2})\b", re.I)
WEIGHT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)", re.I)

# keyword -> (type, default hours of work)
KINDS = [
    (r"final\s+exam(?:ination)?", "exam", 12),
    (r"mid-?\s?term(?:\s+(?:exam|test))?", "exam", 8),
    (r"exam(?:ination)?", "exam", 8),
    (r"(?:class\s+)?test", "exam", 6),
    (r"quiz(?:zes)?", "quiz", 2),
    (r"final\s+project|capstone", "assignment", 12),
    (r"project", "assignment", 8),
    (r"(?:programming\s+)?assignment", "assignment", 5),
    (r"home\s?work(?:\s+sets?)?|problem\s+sets?|p-?sets?", "assignment", 3),
    (r"lab(?:oratory)?(?:\s+report)?", "assignment", 3),
    (r"essay", "assignment", 6),
    (r"(?:research\s+|term\s+)?paper", "assignment", 8),
    (r"(?:statistical\s+|final\s+|lab\s+)?report", "assignment", 6),
    (r"(?:group\s+|oral\s+)?presentation", "assignment", 5),
    (r"proposal", "assignment", 4),
    (r"case\s+stud(?:y|ies)(?:\s+analysis)?", "assignment", 5),
    (r"portfolio", "assignment", 6),
    (r"thesis|dissertation", "assignment", 15),
    (r"participation|attendance", "assignment", 0),
    (r"reading", "reading", 2),
]
KIND_RES = [(re.compile(r"\b" + p + r"\b", re.I), t, h) for p, t, h in KINDS]

# Lines that look like a keyword but are not deliverables
NOISE = re.compile(
    r"late\s+submission|lose\s+\d|penalt|required\s+to\s+sit|office\s+hours|"
    r"should\s+be\s+read|academic\s+integrity|plagiar|policy|policies",
    re.I,
)


def _year_for(month: int, day: int, term_start: date) -> int:
    """Pick the year that puts the date nearest after the term start."""
    y = term_start.year
    try:
        if date(y, month, day) < term_start.replace(day=1) and (term_start.month - month) > 2:
            return y + 1
    except ValueError:
        pass
    return y


def find_dates(text: str, term_start: date) -> list[tuple[int, date]]:
    """All explicit dates in the text, with their position, in reading order."""
    found = []
    taken = []
    for rx, kind in DATE_PATTERNS:
        for m in rx.finditer(text):
            if any(a <= m.start() < b for a, b in taken):
                continue
            try:
                if kind == "ymd":
                    d = date(int(m[1]), int(m[2]), int(m[3]))
                elif kind == "mdy":
                    mo, dd = MONTHS[m[1].lower()[:3]], int(m[2])
                    y = int(m[3]) if m[3] else _year_for(mo, dd, term_start)
                    d = date(y, mo, dd)
                elif kind == "dmy":
                    dd, mo = int(m[1]), MONTHS[m[2].lower()[:3]]
                    y = int(m[3]) if m[3] else _year_for(mo, dd, term_start)
                    d = date(y, mo, dd)
                else:
                    a, b, y = int(m[1]), int(m[2]), int(m[3])
                    y = y + 2000 if y < 100 else y
                    mo, dd = (b, a) if a > 12 else (a, b)
                    d = date(y, mo, dd)
            except (ValueError, KeyError):
                continue
            found.append((m.start(), d))
            taken.append((m.start(), m.end()))
    found.sort(key=lambda x: x[0])
    return found


def _kind(text: str):
    for rx, t, h in KIND_RES:
        m = rx.search(text)
        if m:
            return m, t, h
    return None, None, None


def _title_from_line(line: str, match) -> str:
    """Use the whole line as the title when it is short (a table cell), else the keyword."""
    clean = re.sub(r"\s+", " ", line).strip(" :-|•\t")
    if len(clean) <= 60 and not WEIGHT_RE.search(clean) and not find_dates(clean, date.today()):
        return clean
    word = match.group(0)
    # keep a trailing number like "Quiz 2" or "Assignment 3"
    tail = re.match(r"\s*(\d{1,2}|[IVX]{1,4})\b(?!\s*(?:%|/|percent))", line[match.end():])
    title = (word + (" " + tail.group(1) if tail else "")).strip()
    return title[:1].upper() + title[1:]


def _row(title, kind, hours, d, week, weight, topics=None):
    return {
        "title": title,
        "type": kind,
        "due_date": d.isoformat() if d else None,
        "relative_date": f"Week {week}" if (week and not d) else None,
        "grade_weight": weight or 0,
        "est_hours": hours,
        "topics": topics or [],
    }


def _from_table_lines(lines: list[str], term_start: date) -> list[dict]:
    """Tables come out of PDFs as one cell per line: title, then date, then weight."""
    rows = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m, kind, hours = _kind(line)
        # Only short, cell-like lines here; prose is handled by _from_sentences
        if not m or NOISE.search(line) or len(line) > 60 or len(line.split()) > 8:
            i += 1
            continue
        # Collect the cells that follow until the next title-like line
        block = [line]
        j = i + 1
        while j < len(lines) and j <= i + 3:
            nxt = lines[j]
            if _kind(nxt)[0] and not (WEIGHT_RE.fullmatch(nxt.strip()) or WEEK_RE.fullmatch(nxt.strip())):
                break
            block.append(nxt)
            j += 1
        joined = " | ".join(block)
        dates = [d for _, d in find_dates(joined, term_start)]
        week = WEEK_RE.search(joined)
        weight = WEIGHT_RE.search(joined)
        if dates or week or weight:
            rows.append(_row(
                _title_from_line(line, m), kind, hours,
                dates[0] if dates else None,
                int(week.group(1)) if week else None,
                float(weight.group(1)) if weight else 0,
            ))
            i = j
        else:
            i += 1
    return rows


def _from_sentences(text: str, term_start: date) -> list[dict]:
    """Prose syllabi: 'The final exam will be held on January 14, 2027 and is worth 28%.'"""
    flat = re.sub(r"\s+", " ", text)
    sentences = re.split(r"(?<=[.;!?])\s+(?=[A-Z])", flat)
    rows = []
    for k, s in enumerate(sentences):
        if NOISE.search(s):
            continue
        m, kind, hours = _kind(s)
        if not m:
            continue
        dates = [d for _, d in find_dates(s, term_start)]
        week = WEEK_RE.search(s)
        weight = WEIGHT_RE.search(s)
        # "Each homework set is worth 3%" often sits in the next sentence
        if not weight and k + 1 < len(sentences) and re.search(r"\beach\b", sentences[k + 1], re.I):
            weight = WEIGHT_RE.search(sentences[k + 1])
        if not (dates or week or weight):
            continue
        if not (dates or week) and re.match(r"\s*each\b", s, re.I):
            continue  # "Each homework set is worth 3%" describes rows already found
        title = _title_from_line(s, m)
        title = title[:1].upper() + title[1:]
        w = float(weight.group(1)) if weight else 0
        distinct = sorted(set(dates))
        repeating = len(distinct) > 2 or (
            len(distinct) > 1
            and re.search(r"\b(every|each|weekly|biweekly|fortnightly)\b|s$", s + " " + m.group(0), re.I)
        )
        if repeating:
            base = re.sub(r"\s*sets?$", "", title, flags=re.I).rstrip("s") if title.lower().endswith(("sets", "set")) else title
            for n, d in enumerate(distinct, 1):
                rows.append(_row(f"{base} {n}", kind, hours, d, None, w))
        else:
            rows.append(_row(title, kind, hours, dates[0] if dates else None,
                             int(week.group(1)) if week else None, w))
    return rows


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())


def extract_rows(text: str, term_start: date) -> list[dict]:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    rows = _from_table_lines(lines, term_start)
    key_of = lambda r: (_norm(r["title"]), r["due_date"], r["relative_date"])
    seen = {key_of(r) for r in rows}
    seen_titles = {_norm(r["title"]) for r in rows}
    for r in _from_sentences(text, term_start):
        key = key_of(r)
        if key in seen or _norm(r["title"]) in seen_titles:
            continue
        seen.add(key)
        rows.append(r)
    # Drop generic one-word rows that duplicate a more specific row on the same date
    out = []
    for r in rows:
        dup = any(
            o is not r and (o["due_date"], o["relative_date"]) == (r["due_date"], r["relative_date"])
            and (r["due_date"] or r["relative_date"])
            and _norm(r["title"]) in _norm(o["title"]) and len(o["title"]) > len(r["title"])
            for o in rows
        )
        if not dup:
            out.append(r)
    return out
