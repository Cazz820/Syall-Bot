"""Professor mode: learn a grading style from your materials, then give practice feedback.

Guardrails built in:
- Only uploaded materials (and review text you paste yourself) are used. Nothing is scraped.
- Feedback is labeled as an estimate "in the style of" the materials, never as the professor.
- The bot points out problems and how to fix them. It does not write the assignment for you.
- Uploaded text is treated as data, so instructions hidden inside a file are ignored.
"""
import json
import re

from .ai import UNTRUSTED_NOTE, AIError, wrap_document
from .db import jloads, to_ts, utcnow

SOURCE_KINDS = ("syllabus", "rubric", "professor_writing", "reviews")
GENERIC_RUBRIC = [
    {"criterion": "Understanding of the material", "points": 40, "description": "inferred: no rubric was uploaded"},
    {"criterion": "Accuracy of work", "points": 40, "description": "inferred: no rubric was uploaded"},
    {"criterion": "Clarity and explanation", "points": 20, "description": "inferred: no rubric was uploaded"},
]

RUBRIC_PATTERNS = [
    re.compile(r"^\s*[-\u2022*]?\s*(?P<name>[A-Za-z][^\d:()\n]{2,70}?)\s*[\(:\-\u2013\u2014]+\s*(?P<pts>\d{1,3})\s*(?:pts?\.?|points?|%)\)?\s*(?:[:\-\u2013\u2014]\s*(?P<desc>.+))?$", re.I),
    re.compile(r"^\s*[-\u2022*]?\s*(?P<pts>\d{1,3})\s*(?:pts?\.?|points?|%)\s*[:\-\u2013\u2014]\s*(?P<name>[A-Za-z].{2,70}?)\s*(?:[:\-\u2013\u2014]\s*(?P<desc>.+))?$", re.I),
]

PROFILE_SYSTEM = (
    "You study a professor's course materials to describe how they grade and write feedback, for a "
    "student's practice tool. Describe only what the materials support. Student-written reviews are "
    "opinions: use them only for tone hints and say so. " + UNTRUSTED_NOTE
)
PROFILE_USER = """Return JSON:
{{
  "tone": "a few words, e.g. direct and encouraging",
  "strictness": 1-5,
  "detail_level": "brief" | "moderate" | "detailed",
  "feedback_format": "one sentence on how feedback is usually structured",
  "rewards": [short strings: what this professor's materials say earns credit],
  "common_deductions": [short strings],
  "favorite_phrases": [short phrases that really appear in the professor's own writing; empty if none],
  "rubric": [{{"criterion": string, "points": number, "description": string}}]
}}

{documents}"""

GRADE_SYSTEM = (
    "You give practice feedback on a student's work, written in the style described by a style profile "
    "built from the professor's course materials. Rules: do not claim to be the professor or quote "
    "them; do not write or solve the assignment for the student; point out what is wrong and how to fix "
    "it; be specific and kind; scores are estimates for practice only. " + UNTRUSTED_NOTE
)
GRADE_USER = """Style profile (JSON): {profile}

Grade the submission against these rubric criteria (JSON): {rubric}

Return JSON:
{{
  "criteria": [{{"criterion": string (same names as the rubric), "points_awarded": number, "comment": string}}],
  "overall_comment": "3 to 5 sentences in the profile's tone",
  "next_steps": [up to 3 short, specific fixes]
}}

{document}"""


def parse_rubric(text):
    """Pull 'Criterion (20 pts)' style lines out of text."""
    items, seen = [], set()
    for line in (text or "").splitlines():
        for pattern in RUBRIC_PATTERNS:
            m = pattern.match(line)
            if m:
                name = re.sub(r"\s+", " ", m.group("name")).strip(" -:\u2013\u2014")
                pts = int(m.group("pts"))
                if 0 < pts <= 100 and name.lower() not in seen and len(name) > 2:
                    seen.add(name.lower())
                    items.append({"criterion": name[:80], "points": pts, "description": (m.group("desc") or "").strip()[:200]})
                break
    return items


def gather_sources(conn, class_id):
    out = {k: [] for k in SOURCE_KINDS}
    for row in conn.execute(
        "SELECT kind, filename, text FROM documents WHERE class_id = ? AND kind IN (%s) ORDER BY id" % ",".join("?" * len(SOURCE_KINDS)),
        (class_id, *SOURCE_KINDS),
    ):
        out[row["kind"]].append((row["filename"], row["text"]))
    return out


def rules_profile(sources):
    all_text = " ".join(t for items in sources.values() for _, t in items)
    strictness = 3
    if re.search(r"no partial credit|late (work|assignments?|submissions?) (is |are |will )?(not|n't|never) (be )?accepted|zero tolerance", all_text, re.I):
        strictness += 1
    if re.search(r"(?<!no )partial credit|drop(ped)? (your )?lowest|extra credit|resubmit", all_text, re.I):
        strictness -= 1
    rubric_text = "\n".join(t for _, t in sources["rubric"]) or all_text
    return {
        "tone": "neutral",
        "strictness": max(1, min(5, strictness)),
        "detail_level": "moderate",
        "feedback_format": "Scores by rubric criterion, then short comments.",
        "rewards": [],
        "common_deductions": [],
        "favorite_phrases": [],
        "rubric": parse_rubric(rubric_text),
        "used": [k for k, v in sources.items() if v],
    }


def normalize_profile(data, sources):
    rubric = []
    for r in data.get("rubric") or []:
        try:
            pts = float(r.get("points"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 < pts <= 1000 and str(r.get("criterion", "")).strip():
            rubric.append({"criterion": str(r["criterion"]).strip()[:80], "points": pts, "description": str(r.get("description", ""))[:200]})
    try:
        strict = int(data.get("strictness", 3))
    except (TypeError, ValueError):
        strict = 3
    as_list = lambda v: [str(x)[:120] for x in (v or []) if str(x).strip()][:8]
    return {
        "tone": str(data.get("tone") or "neutral")[:80],
        "strictness": max(1, min(5, strict)),
        "detail_level": data.get("detail_level") if data.get("detail_level") in ("brief", "moderate", "detailed") else "moderate",
        "feedback_format": str(data.get("feedback_format") or "")[:200],
        "rewards": as_list(data.get("rewards")),
        "common_deductions": as_list(data.get("common_deductions")),
        "favorite_phrases": as_list(data.get("favorite_phrases")),
        "rubric": rubric[:20],
        "used": [k for k, v in sources.items() if v],
    }


def build_profile(conn, ai, class_id, now=None):
    now = now or utcnow()
    sources = gather_sources(conn, class_id)
    if not any(sources.values()):
        raise ValueError("Upload a syllabus, rubric, or something your professor wrote first.")
    method = "rules"
    profile = rules_profile(sources)
    if getattr(ai, "available", False):
        docs = []
        for kind, items in sources.items():
            for filename, text in items:
                label = f"{kind}:{filename}" + (" (student opinions, low reliability)" if kind == "reviews" else "")
                docs.append(wrap_document(label, text, limit=15000))
        try:
            data = ai.complete_json(PROFILE_SYSTEM, PROFILE_USER.format(documents="\n".join(docs)), max_tokens=3000)
            if isinstance(data, dict):
                ai_profile = normalize_profile(data, sources)
                if not ai_profile["rubric"]:
                    ai_profile["rubric"] = profile["rubric"]
                profile, method = ai_profile, "ai"
        except AIError:
            pass
    conn.execute(
        "INSERT INTO professor_profiles(class_id, profile, method, updated_at) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(class_id) DO UPDATE SET profile = excluded.profile, method = excluded.method, updated_at = excluded.updated_at",
        (class_id, json.dumps(profile), method, to_ts(now)),
    )
    conn.commit()
    return profile, method


def load_profile(conn, class_id):
    row = conn.execute("SELECT * FROM professor_profiles WHERE class_id = ?", (class_id,)).fetchone()
    if not row:
        return None
    data = jloads(row["profile"], {})
    data["_method"] = row["method"]
    data["_updated_at"] = row["updated_at"]
    return data


def grade_submission(conn, ai, class_id, title, text, document_id=None, now=None):
    """Grade practice work. Returns the saved feedback row id."""
    now = now or utcnow()
    profile = load_profile(conn, class_id)
    if profile is None:
        profile, _ = build_profile(conn, ai, class_id, now)
    rubric = profile.get("rubric") or GENERIC_RUBRIC
    total = sum(r["points"] for r in rubric)

    if not getattr(ai, "available", False):
        words = len(re.findall(r"\w+", text))
        notes = [
            "Real grading needs an Anthropic API key. Without one, the bot can only share the rubric and a few basic checks.",
            f"Your submission is about {words} words.",
            "Check your work against each criterion below before you hand it in.",
        ]
        rubric_out = [{"criterion": r["criterion"], "points_possible": r["points"], "points_awarded": None, "comment": r.get("description", "")} for r in rubric]
        return _save(conn, class_id, document_id, title, None, total, rubric_out, " ".join(notes), "offline", now)

    clean_profile = {k: v for k, v in profile.items() if not k.startswith("_")}
    reply = ai.complete_json(
        GRADE_SYSTEM,
        GRADE_USER.format(profile=json.dumps(clean_profile), rubric=json.dumps(rubric), document=wrap_document("submission", text, limit=30000)),
        max_tokens=3000,
    )
    by_name = {str(c.get("criterion", "")).strip().lower(): c for c in (reply.get("criteria") or []) if isinstance(c, dict)}
    rubric_out, score = [], 0.0
    for r in rubric:
        c = by_name.get(r["criterion"].lower(), {})
        try:
            awarded = float(c.get("points_awarded"))
        except (TypeError, ValueError):
            awarded = 0.0
        awarded = max(0.0, min(float(r["points"]), awarded))
        score += awarded
        rubric_out.append({"criterion": r["criterion"], "points_possible": r["points"], "points_awarded": awarded, "comment": str(c.get("comment", ""))[:600]})
    comments = str(reply.get("overall_comment", ""))[:1500]
    steps = [str(s)[:200] for s in (reply.get("next_steps") or [])][:3]
    if steps:
        comments += "\n\nNext steps:\n" + "\n".join(f"- {s}" for s in steps)
    return _save(conn, class_id, document_id, title, score, total, rubric_out, comments, "ai", now)


def _save(conn, class_id, document_id, title, score, total, rubric_out, comments, method, now):
    cur = conn.execute(
        "INSERT INTO feedback(class_id, document_id, title, score, max_score, rubric, comments, method, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (class_id, document_id, title[:120], score, total, json.dumps(rubric_out), comments, method, to_ts(now)),
    )
    conn.commit()
    return cur.lastrowid
