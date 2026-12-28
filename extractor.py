"""Read a syllabus and pull out dates, materials, topics and what the course teaches.

With an AI key the model does the reading. Without one, simple rules handle
common syllabus layouts. Both paths return the same shape:

    {course_name, professor, term, summary, outcomes[], events[], materials[], topics[], grading[], method}
"""
import re
from collections import Counter
from datetime import date

from . import grades
from .ai import UNTRUSTED_NOTE, AIError, wrap_document

EVENT_KINDS = ("exam", "quiz", "homework", "project", "other")
MAX_EVENTS = 80
MAX_TOPICS = 40
MAX_MATERIALS = 30

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

DATE_RE = re.compile(
    r"""
    (?P<iso>\b\d{4}-\d{2}-\d{2}\b)
    |(?P<slash>\b(?P<m1>\d{1,2})/(?P<d1>\d{1,2})(?:/(?P<y1>\d{4}|\d{2}))?\b)
    |(?P<named>\b(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|
        Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+
        (?P<day>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<y2>\d{4}))?\b)
    """,
    re.X | re.I,
)

KIND_PATTERNS = [
    ("exam", re.compile(r"\b(midterm|mid-term|final exam|final|exam|examination)\b", re.I)),
    ("quiz", re.compile(r"\bquiz(?:zes)?\b", re.I)),
    ("project", re.compile(r"\b(project|paper|presentation|report|essay|lab|case study|case brief|capstone)\b", re.I)),
    ("homework", re.compile(r"\b(homework|assignment|problem set|pset|hw|worksheet|reading response|due)\b", re.I)),
]

HEADING_WORDS = re.compile(
    r"^(?:[\d.]+\s*)?(course\s+)?(description|overview|materials?|required\s+(?:materials?|texts?|reading|textbooks?)|"
    r"textbooks?|readings?|topics?|course\s+(?:outline|schedule|content|goals?)|schedule|weekly\s+schedule|"
    r"learning\s+(?:objectives?|outcomes?|goals?)|what\s+you\s+will\s+learn|grading|grade\s+breakdown|policies|"
    r"important\s+dates|exam\s+dates?|assignments?|office\s+hours|contact|attendance|academic\s+integrity|"
    r"required\s+and\s+recommended\s+texts?|units?)\s*:?\s*$",
    re.I,
)
MATERIAL_HEAD = re.compile(r"materials?|textbooks?|required\s+(?:texts?|reading)|readings?", re.I)
TOPIC_HEAD = re.compile(
    r"topics?|course\s+(?:outline|schedule|content)|weekly\s+schedule|^schedule|units?|what\s+you\s+will\s+learn", re.I
)
OUTCOME_HEAD = re.compile(r"learning\s+(?:objectives?|outcomes?|goals?)|course\s+goals?|what\s+you\s+will\s+learn", re.I)
SUMMARY_HEAD = re.compile(r"(course\s+)?(description|overview)", re.I)

NOT_A_TOPIC = re.compile(
    r"\b(midterm|final|exam|quiz|no class|holiday|break|review|catch[- ]?up|presentations?|"
    r"office hours|syllabus|introduction to the course|welcome|due)\b",
    re.I,
)


# ---------------------------------------------------------------- dates

def _safe_date(y, m, d):
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def find_dates(line, default_year, fall_term=False):
    """Return [(start, end, date)] for each date written in a line."""
    found = []
    for m in DATE_RE.finditer(line):
        if m.group("iso"):
            y, mo, d = m.group("iso").split("-")
            dt = _safe_date(y, mo, d)
        elif m.group("slash"):
            year = m.group("y1")
            if year and len(year) == 2:
                year = 2000 + int(year)
            dt = _safe_date(year or default_year, m.group("m1"), m.group("d1"))
            if dt and not m.group("y1") and fall_term and dt.month <= 6:
                dt = _safe_date(default_year + 1, dt.month, dt.day)
        else:
            mon = MONTHS[m.group("mon")[:3].lower()]
            year = m.group("y2") or default_year
            dt = _safe_date(year, mon, m.group("day"))
            if dt and not m.group("y2") and fall_term and dt.month <= 6:
                dt = _safe_date(default_year + 1, dt.month, dt.day)
        if dt:
            found.append((m.start(), m.end(), dt))
    return found


def _guess_year(text, today=None):
    years = [int(y) for y in re.findall(r"\b(20\d{2})\b", text)]
    if years:
        return Counter(years).most_common(1)[0][0]
    return (today or date.today()).year


def _fall_term(text):
    return bool(re.search(r"\bfall\s+20\d{2}\b", text, re.I))


# ---------------------------------------------------------------- helpers

def _clean(s):
    s = re.sub(r"^[\s\-\u2022\u25cf*\u2013\u2014]+", "", s.strip())
    s = re.sub(r"^\d+[.)]\s+", "", s)
    return re.sub(r"\s+", " ", s).strip(" -:|,;()")


def _event_kind(text):
    for kind, pattern in KIND_PATTERNS:
        if pattern.search(text):
            return kind
    return None


def _is_heading(line):
    stripped = line.strip()
    if not stripped or len(stripped) > 70:
        return False
    return bool(HEADING_WORDS.match(stripped.rstrip(":")) or HEADING_WORDS.match(stripped))


def _sections(lines):
    """Split lines into [(heading, [lines])] using known heading words."""
    sections, current_head, buf = [], "", []
    for line in lines:
        if _is_heading(line):
            sections.append((current_head, buf))
            current_head, buf = line.strip().rstrip(":"), []
        else:
            buf.append(line)
    sections.append((current_head, buf))
    return sections


def _strip_dates(line):
    out = DATE_RE.sub(" ", line)
    out = re.sub(r"\(\s*\)", " ", out)
    out = re.sub(r"^\s*week\s+\d+\s*[:.\-]?\s*", "", out, flags=re.I)
    out = re.sub(r"\b(due|on|by|date)\b\s*[:\-]?\s*$", "", out, flags=re.I)
    return out


# ---------------------------------------------------------------- rules

def extract_with_rules(text, today=None):
    lines = [ln.rstrip() for ln in text.splitlines()]
    nonblank = [ln.strip() for ln in lines if ln.strip()]
    default_year = _guess_year(text, today)
    fall = _fall_term(text)

    result = {
        "course_name": nonblank[0][:120] if nonblank else "Untitled class",
        "professor": "",
        "term": "",
        "summary": "",
        "outcomes": [],
        "events": [],
        "materials": [],
        "topics": [],
        "grading": grades.parse_grading(text),
        "method": "rules",
    }
    for ln in nonblank[:12]:
        if re.match(r"^[A-Z]{2,5}\s?-?\s?\d{3}[A-Za-z]?\b", ln):
            result["course_name"] = ln[:120]
            break

    m = re.search(r"(?:Instructor|Professor|Prof\.|Lecturer)\s*:?\s*((?:Dr\.\s*)?[A-Z][A-Za-z.'\- ]{2,50})", text)
    if m:
        result["professor"] = re.split(r"\s{2,}|\||\bEmail\b|\bOffice\b", m.group(1))[0].strip()
    m = re.search(r"\b(Spring|Summer|Fall|Winter)\s+(20\d{2})\b", text, re.I)
    if m:
        result["term"] = f"{m.group(1).title()} {m.group(2)}"

    # events
    events, seen = [], set()
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        dates = find_dates(s, default_year, fall)
        if not dates:
            continue
        kind = _event_kind(s)
        if not kind:
            continue
        if re.search(r"^week\s+\d+", s, re.I) and not re.search(r"\b(exam|midterm|quiz|due|project|paper)\b", s, re.I):
            continue
        if re.search(r"\b(review|catch[- ]?up|no class|office hours)\b", s, re.I) and not re.search(r"\bdue\b", s, re.I):
            continue  # a review session or a day off is not a deadline
        for i, (start, end, dt) in enumerate(dates):
            if len(dates) == 1:
                title = _clean(_strip_dates(s))
            else:
                before = s[(dates[i - 1][1] if i else 0):start]
                title = _clean(_strip_dates(before)) or _clean(_strip_dates(s[end:]))
            title = re.sub(r"^(exams?|assignments?|due dates?)\s*:\s*", "", title, flags=re.I)
            ev_kind = _event_kind(title) or kind
            title = (title or ev_kind.title())[:90]
            key = (title.lower(), dt)
            if key in seen:
                continue
            seen.add(key)
            events.append({"title": title, "kind": ev_kind, "due_date": dt.isoformat(), "notes": ""})
    events.sort(key=lambda e: e["due_date"])
    result["events"] = events[:MAX_EVENTS]

    sections = _sections(lines)

    # materials
    materials = []
    for head, body in sections:
        if head and MATERIAL_HEAD.search(head):
            for ln in body:
                item = _clean(ln)
                if item and len(item) < 160 and not _is_heading(ln):
                    materials.append(item)
    for ln in nonblank:
        m = re.match(r"^(?:required\s+)?(textbook|text|calculator|software|book)s?\s*:\s*(.+)$", ln, re.I)
        if m:
            materials.append(_clean(f"{m.group(1).title()}: {m.group(2)}"))
    seen_m, out_m = set(), []
    for item in materials:
        key = item.lower()
        if key not in seen_m:
            seen_m.add(key)
            out_m.append({"name": item, "kind": _material_kind(item)})
    result["materials"] = out_m[:MAX_MATERIALS]

    # outcomes and summary
    for head, body in sections:
        if head and OUTCOME_HEAD.search(head):
            result["outcomes"] += [_clean(ln) for ln in body if _clean(ln)][:12]
        elif head and SUMMARY_HEAD.search(head) and not result["summary"]:
            paragraph = " ".join(ln.strip() for ln in body if ln.strip())[:600]
            result["summary"] = paragraph

    # topics
    topics, seen_t = [], set()
    for head, body in sections:
        if not (head and TOPIC_HEAD.search(head)):
            continue
        for ln in body:
            for name in _topic_names(ln):
                key = name.lower()
                if key not in seen_t:
                    seen_t.add(key)
                    topics.append({"name": name, "summary": ""})
    if not topics:  # fall back to "Week N: Topic" lines anywhere
        for ln in nonblank:
            if re.match(r"^(week|unit|module|chapter)\s+\d+", ln, re.I):
                for name in _topic_names(ln):
                    if name.lower() not in seen_t:
                        seen_t.add(name.lower())
                        topics.append({"name": name, "summary": ""})
    result["topics"] = topics[:MAX_TOPICS]
    return result


def _material_kind(name):
    low = name.lower()
    if re.search(r"textbook|book|text\b|edition|reading", low):
        return "book"
    if re.search(r"calculator|excel|python|software|laptop|account|license|tool", low):
        return "tool"
    return "other"


def _topic_names(line):
    s = line.strip()
    if not s:
        return []
    s = DATE_RE.sub(" ", s)
    s = re.sub(r"\(\s*[,\-\u2013 ]*\)", " ", s)
    s = re.sub(r"^(weeks?|unit|module|chapter|lecture|session)\s*\d+(?:\s*[-\u2013]\s*\d+)?\s*[:.\-\u2013)]?\s*", "", s, flags=re.I)
    s = re.sub(r"^[\s\-\u2022\u25cf*\d.)]+", "", s)
    names = []
    for part in re.split(r"\s*;\s*", s):
        name = _clean(part)
        if 3 <= len(name) <= 90 and not NOT_A_TOPIC.search(name):
            names.append(name[0].upper() + name[1:])
    return names


# ---------------------------------------------------------------- AI

SYSTEM_PROMPT = (
    "You read university course syllabi for a student study app. Extract facts exactly as written; "
    "never invent dates or topics. " + UNTRUSTED_NOTE
)

USER_PROMPT = """Read the syllabus and return JSON with this shape:
{{
  "course_name": string,
  "professor": string or "",
  "term": string or "",
  "summary": "two plain-English sentences on what the course is about",
  "outcomes": [up to 8 short strings: what the student will know or be able to do],
  "events": [{{"title": string, "kind": "exam"|"quiz"|"homework"|"project"|"other", "due_date": "YYYY-MM-DD", "notes": string}}],
  "materials": [{{"name": string, "kind": "book"|"tool"|"other"}}],
  "topics": [{{"name": string, "summary": "one plain-English sentence"}}],
  "grading": [{{"name": string, "weight_percent": number}}]
}}
Rules: use ISO dates; if a date has no year use the term's year; list topics in teaching order,
without exams or holidays; "grading" lists each graded category and its percent of the final grade exactly as written; skip anything you cannot find (empty list).

{document}"""


def extract_with_ai(text, ai):
    data = ai.complete_json(SYSTEM_PROMPT, USER_PROMPT.format(document=wrap_document("syllabus", text)), max_tokens=6000)
    if not isinstance(data, dict):
        raise AIError("Unexpected reply shape")
    return normalize(data, method="ai")


def normalize(data, method):
    """Make sure every field has the expected type and a sane size."""
    events = []
    for e in data.get("events") or []:
        if not isinstance(e, dict):
            continue
        try:
            due = date.fromisoformat(str(e.get("due_date", ""))[:10]).isoformat()
        except ValueError:
            continue
        kind = e.get("kind") if e.get("kind") in EVENT_KINDS else "other"
        title = str(e.get("title") or kind.title()).strip()[:90]
        events.append({"title": title, "kind": kind, "due_date": due, "notes": str(e.get("notes") or "")[:300]})
    events.sort(key=lambda e: e["due_date"])
    materials = [
        {"name": str(m.get("name") or m)[:160] if isinstance(m, dict) else str(m)[:160],
         "kind": (m.get("kind") if isinstance(m, dict) and m.get("kind") in ("book", "tool", "other") else "other")}
        for m in (data.get("materials") or [])
        if (m.get("name") if isinstance(m, dict) else m)
    ]
    topics = []
    for t in data.get("topics") or []:
        name = (t.get("name") if isinstance(t, dict) else str(t)) or ""
        name = str(name).strip()[:90]
        if name:
            topics.append({"name": name, "summary": str(t.get("summary", "") if isinstance(t, dict) else "")[:300]})
    return {
        "course_name": str(data.get("course_name") or "Untitled class").strip()[:120],
        "professor": str(data.get("professor") or "").strip()[:80],
        "term": str(data.get("term") or "").strip()[:40],
        "summary": str(data.get("summary") or "").strip()[:800],
        "outcomes": [str(o).strip()[:200] for o in (data.get("outcomes") or []) if str(o).strip()][:12],
        "events": events[:MAX_EVENTS],
        "materials": materials[:MAX_MATERIALS],
        "topics": topics[:MAX_TOPICS],
        "grading": grades.normalize_grading(data.get("grading")),
        "method": method,
    }


def extract_syllabus(text, ai=None, today=None):
    """Use AI if available (falling back to rules on any AI problem)."""
    if ai is not None and getattr(ai, "available", False):
        try:
            result = extract_with_ai(text, ai)
            if result["events"] or result["topics"]:
                return result
        except AIError:
            pass
    return extract_with_rules(text, today)
