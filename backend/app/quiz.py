import json

from app.extract import call_llm

PROMPT = """You are a friendly study coach. The student's tasks for today:
{tasks}

Return ONLY a JSON object, no markdown, with:
  "briefing": 2 or 3 short spoken sentences telling the student what to focus on today (mention course and task names and the total study time, written exactly like this: {total}),
  "questions": an array of exactly 3 multiple-choice questions testing basic knowledge of the topics listed in these tasks. Each question has:
     "question": string,
     "options": array of exactly 4 strings,
     "answer_index": number 0 to 3,
     "explanation": one short sentence.
Rules:
- Base every question on the topics listed above. If a task lists no topics, ask a basic question about the course subject named in the task.
- The questions are read aloud, so keep each question under 25 words and each option under 8 words.
- Never use "all of the above" or "none of the above".
- Write times in words, like "2 hours". Never write "2.0" or "2h".
- Use simple language. Never invent deadlines."""


def spoken_hours(h) -> str:
    """Turn 2.0 into '2 hours', 1.5 into '1 and a half hours' so the voice reads it naturally."""
    h = round(float(h), 2)
    whole = int(h)
    frac = round(h - whole, 2)
    if frac == 0:
        return f"{whole} {'hour' if whole == 1 else 'hours'}"
    words = {0.25: "a quarter", 0.5: "a half", 0.75: "three quarters"}
    if frac in words:
        if whole == 0:
            return {0.25: "a quarter of an hour", 0.5: "half an hour", 0.75: "three quarters of an hour"}[frac]
        return f"{whole} and {words[frac]} hours"
    return f"{h:g} hours"


def _valid(data: dict) -> bool:
    if not isinstance(data.get("briefing"), str):
        return False
    qs = data.get("questions")
    if not isinstance(qs, list) or not qs:
        return False
    for q in qs:
        if not (
            isinstance(q, dict)
            and isinstance(q.get("question"), str)
            and isinstance(q.get("options"), list)
            and len(q["options"]) == 4
            and q.get("answer_index") in (0, 1, 2, 3)
        ):
            return False
        q["explanation"] = str(q.get("explanation") or "")
    return True


def _line(t: dict) -> str:
    topics = t.get("topics") or []
    kind = f" [{t['type']}]" if t.get("type") else ""
    extra = f" topics: {', '.join(topics)}" if topics else ""
    return f"- {t['course']}: {t['title']}{kind} ({spoken_hours(t['hours'])}){extra}"


def _options(correct: str, pool: list[str], fillers: list[str]) -> tuple[list[str], int] | None:
    """Four distinct options with the correct one at a stable, varied position."""
    opts = [correct]
    for o in pool + fillers:
        if o and o.lower() not in {x.lower() for x in opts}:
            opts.append(o)
        if len(opts) == 4:
            break
    if len(opts) < 4:
        return None
    idx = sum(map(ord, correct)) % 4
    opts[0], opts[idx] = opts[idx], opts[0]
    return opts, idx


def plan_quiz(tasks: list[dict], context: list[dict]) -> list[dict]:
    """Questions built from the plan itself, used when the AI is unavailable.

    They check that the student knows what today is about (topics, workload,
    priorities), so the voice session still has a quiz without an AI key.
    """
    qs = []
    other_topics = [tp for t in context for tp in (t.get("topics") or [])]
    generic_topics = ["Course introduction", "Group logistics", "Exam registration", "Library skills"]

    with_topics = [t for t in tasks if t.get("topics")]
    if with_topics:
        t = max(with_topics, key=lambda x: x["hours"])
        mine = set(t["topics"])
        res = _options(t["topics"][0], [x for x in other_topics if x not in mine], generic_topics)
        if res:
            qs.append({
                "question": f"Which topic is part of today's {t['title']} for {t['course']}?",
                "options": res[0], "answer_index": res[1],
                "explanation": f"{t['title']} covers {', '.join(t['topics'][:3])}.",
            })

    # Only ask "which gets the most time" when one task clearly does
    by_title = {}
    for t in tasks:
        by_title[t["title"]] = by_title.get(t["title"], 0) + t["hours"]
    ranked = sorted(by_title.items(), key=lambda kv: -kv[1])
    top_title, top_hours = ranked[0]
    clear_winner = len(ranked) == 1 or ranked[1][1] < top_hours
    titles = [t for t, _ in ranked[1:]]
    titles += [t["title"] for t in context if t["title"] not in by_title]
    res = _options(top_title, list(dict.fromkeys(titles)), ["Class participation", "Optional reading", "Revision notes"])
    top = {"title": top_title, "hours": top_hours}
    if res and clear_winner:
        qs.append({
            "question": "Which task gets the most study time today?",
            "options": res[0], "answer_index": res[1],
            "explanation": f"{top['title']} has {spoken_hours(top['hours'])} planned.",
        })

    total = round(sum(t["hours"] for t in tasks), 2)
    wrong = [spoken_hours(x) for x in (total + 1, max(total - 0.5, 0.25), total + 2.5, total * 2)]
    res = _options(spoken_hours(total), wrong, [])
    if res:
        qs.append({
            "question": "How much study time is planned for today in total?",
            "options": res[0], "answer_index": res[1],
            "explanation": f"Today adds up to {spoken_hours(total)}.",
        })
    return qs[:3]


def make_quiz(tasks: list[dict], context: list[dict] | None = None) -> dict:
    if not tasks:
        return {"briefing": "There is nothing planned for this day. Enjoy the break.", "questions": [], "source": "plan"}
    context = context or []
    lines = "\n".join(_line(t) for t in tasks)
    total = round(sum(t["hours"] for t in tasks), 2)
    prompt = PROMPT.replace("{tasks}", lines).replace("{total}", spoken_hours(total))
    for _ in range(2):
        try:
            text = call_llm(prompt)
            data = json.loads(text[text.find("{"): text.rfind("}") + 1])
            if _valid(data):
                data["source"] = "ai"
                return data
        except RuntimeError:
            break  # no AI key: do not retry
        except Exception:
            continue
    # Fallback so the brief, audio and quiz still work without the AI
    names = ", ".join(f"{t['title']} for {t['course']}" for t in tasks[:4])
    n = len(tasks)
    first = max(tasks, key=lambda x: (x["hours"], x.get("type") == "exam"))
    briefing = (
        f"Today you have {n} {'task' if n == 1 else 'tasks'}: {names}. "
        f"That is {spoken_hours(total)} in total. Start with {first['title']}, it needs the most time."
    )
    return {"briefing": briefing, "questions": plan_quiz(tasks, context), "source": "plan"}
