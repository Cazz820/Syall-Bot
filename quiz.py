"""Quizzes: write questions per topic, run an attempt, record answers.

With an AI key, questions are multiple choice written for each topic. Without
one, each topic gets a self-rating question (you say how well you know it).
"""
import json
import random
import re

from .ai import UNTRUSTED_NOTE, AIError, wrap_document
from .db import jloads, to_ts, utcnow
from .progress import topic_mastery

SELF_CHOICES = [
    "I have not seen this before",
    "I have heard of it but could not explain it",
    "I could explain the basics",
    "I could explain it and solve problems",
]

QUESTION_SYSTEM = (
    "You write fair multiple-choice questions that test general understanding of a university "
    "course topic for a student's self-check. One answer is clearly correct. " + UNTRUSTED_NOTE
)
QUESTION_USER = """Course: {course}
Topic: {topic}
Topic summary: {summary}

Write {n} multiple-choice questions on this topic. Return a JSON array:
[{{"prompt": string, "choices": [exactly 4 strings], "answer_index": 0-3, "explanation": "one or two plain sentences"}}]
Vary which position holds the right answer. Cover different ideas, from basic to harder.

{document}"""


def valid_question(q):
    return (
        isinstance(q, dict)
        and isinstance(q.get("prompt"), str)
        and q["prompt"].strip()
        and isinstance(q.get("choices"), list)
        and len(q["choices"]) == 4
        and all(isinstance(c, str) and c.strip() for c in q["choices"])
        and isinstance(q.get("answer_index"), int)
        and 0 <= q["answer_index"] <= 3
    )


def _words(text):
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower())}


def find_excerpts(conn, class_id, topic, limit=1800, max_parts=3):
    """Pick the passages of the student's own material that best match a topic.

    Looks at notes, slides and readings first, then the syllabus. Returns (filename, passage) pairs.
    """
    want = _words(f"{topic['name']} {topic['summary'] or ''}")
    docs = conn.execute(
        "SELECT filename, text, kind FROM documents WHERE class_id = ? AND kind IN ('notes', 'syllabus') "
        "ORDER BY CASE kind WHEN 'notes' THEN 0 ELSE 1 END, id", (class_id,)).fetchall()
    scored = []
    for d in docs:
        for para in re.split(r"\n\s*\n", d["text"] or ""):
            para = para.strip()
            if len(para) < 40:
                continue
            hits = len(want & _words(para))
            if hits:
                scored.append((hits + (100 if d["kind"] == "notes" else 0), d["filename"], para))   # own notes always rank first
    scored.sort(key=lambda t: -t[0])
    out, used = [], 0
    for _score, name, para in scored[:max_parts]:
        para = para[: max(200, limit - used)]
        out.append((name, para))
        used += len(para)
        if used >= limit:
            break
    return out


def generate_questions(ai, course, topic, n, context=""):
    data = ai.complete_json(
        QUESTION_SYSTEM,
        QUESTION_USER.format(
            course=course, topic=topic["name"], summary=topic["summary"] or "(none)", n=n,
            document=wrap_document("class-material", context, limit=6000),
        ),
        max_tokens=3000,
    )
    if isinstance(data, dict):
        data = data.get("questions", [])
    return [q for q in data if valid_question(q)][:n]


def ensure_questions(conn, ai, class_id, topic_ids, per_topic=3, now=None):
    """Make sure each topic has enough questions. Returns how many were added."""
    now = now or utcnow()
    course = conn.execute("SELECT name FROM classes WHERE id = ?", (class_id,)).fetchone()["name"]
    syllabus = conn.execute(
        "SELECT text FROM documents WHERE class_id = ? AND kind = 'syllabus' ORDER BY id LIMIT 1", (class_id,)
    ).fetchone()
    fallback_context = syllabus["text"] if syllabus else ""
    added = 0
    for tid in topic_ids:
        topic = conn.execute("SELECT * FROM topics WHERE id = ?", (tid,)).fetchone()
        parts = find_excerpts(conn, class_id, topic)
        context = "\n\n".join(p for _n, p in parts) or fallback_context
        use_ai = getattr(ai, "available", False)
        kind = "mcq" if use_ai else "self"
        have = conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE topic_id = ? AND kind = ?", (tid, kind)
        ).fetchone()["c"]
        need = (per_topic if use_ai else 1) - have
        if need <= 0:
            continue
        if use_ai:
            try:
                for q in generate_questions(ai, course, topic, need, context):
                    conn.execute(
                        "INSERT INTO questions(class_id, topic_id, kind, prompt, choices, answer_index, explanation, source, created_at) "
                        "VALUES(?, ?, 'mcq', ?, ?, ?, ?, 'ai', ?)",
                        (class_id, tid, q["prompt"].strip(), json.dumps(q["choices"]), q["answer_index"],
                         str(q.get("explanation", ""))[:500], to_ts(now)),
                    )
                    added += 1
                continue
            except AIError:
                kind = "self"  # fall back for this topic
                need = 1 - conn.execute(
                    "SELECT COUNT(*) c FROM questions WHERE topic_id = ? AND kind = 'self'", (tid,)
                ).fetchone()["c"]
                if need <= 0:
                    continue
        conn.execute(
            "INSERT INTO questions(class_id, topic_id, kind, prompt, choices, answer_index, explanation, source, created_at) "
            "VALUES(?, ?, 'self', ?, ?, NULL, '', 'self', ?)",
            (class_id, tid, f"How well could you explain \u201c{topic['name']}\u201d to a classmate?",
             json.dumps(SELF_CHOICES), to_ts(now)),
        )
        added += 1
    conn.commit()
    return added


def pick_topics(conn, class_id, kind):
    """Starter quiz covers every topic; practice quizzes focus on weaker ones."""
    topics = [r["id"] for r in conn.execute("SELECT id FROM topics WHERE class_id = ? ORDER BY position, id", (class_id,))]
    if kind == "starter":
        return topics
    mastery = topic_mastery(conn, class_id)
    weak = [t for t in topics if mastery.get(t) is None or mastery[t] < 0.8]
    return weak or topics


def start_attempt(conn, ai, class_id, kind="starter", per_topic=2, now=None, rng=None):
    now = now or utcnow()
    rng = rng or random.Random()
    topic_ids = pick_topics(conn, class_id, kind)
    if not topic_ids:
        raise ValueError("This class has no topics yet. Add some on the class page first.")
    ensure_questions(conn, ai, class_id, topic_ids, per_topic=max(per_topic, 1), now=now)
    use_kind = "mcq" if getattr(ai, "available", False) else "self"
    chosen = []
    for tid in topic_ids:
        rows = conn.execute(
            "SELECT q.id, (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS seen "
            "FROM questions q WHERE q.topic_id = ? AND q.kind = ? ORDER BY seen, q.id",
            (tid, use_kind),
        ).fetchall()
        if not rows:  # AI questions missing: use self-rating instead
            rows = conn.execute(
                "SELECT q.id, 0 AS seen FROM questions q WHERE q.topic_id = ? AND q.kind = 'self'", (tid,)
            ).fetchall()
        take = per_topic if use_kind == "mcq" else 1
        chosen += [r["id"] for r in rows[:take]]
    rng.shuffle(chosen)
    cur = conn.execute(
        "INSERT INTO quiz_attempts(class_id, kind, started_at) VALUES(?, ?, ?)", (class_id, kind, to_ts(now))
    )
    attempt_id = cur.lastrowid
    for pos, qid in enumerate(chosen):
        conn.execute("INSERT INTO attempt_questions(attempt_id, question_id, position) VALUES(?, ?, ?)", (attempt_id, qid, pos))
    conn.commit()
    return attempt_id


def attempt_progress(conn, attempt_id):
    total = conn.execute("SELECT COUNT(*) c FROM attempt_questions WHERE attempt_id = ?", (attempt_id,)).fetchone()["c"]
    done = conn.execute("SELECT COUNT(*) c FROM answers WHERE attempt_id = ?", (attempt_id,)).fetchone()["c"]
    return done, total


def next_question(conn, attempt_id):
    row = conn.execute(
        "SELECT q.* FROM attempt_questions aq JOIN questions q ON q.id = aq.question_id "
        "WHERE aq.attempt_id = ? AND q.id NOT IN (SELECT question_id FROM answers WHERE attempt_id = ?) "
        "ORDER BY aq.position LIMIT 1",
        (attempt_id, attempt_id),
    ).fetchone()
    if not row:
        return None
    question = dict(row)
    question["choices"] = jloads(row["choices"], [])
    return question


def score_answer(question, chosen_index):
    if chosen_index < 0:
        return 0.0
    if question["kind"] == "self":
        return chosen_index / max(len(SELF_CHOICES) - 1, 1)
    return 1.0 if chosen_index == question["answer_index"] else 0.0


def record_answer(conn, attempt_id, question_id, chosen_index, now=None):
    now = now or utcnow()
    q = conn.execute(
        "SELECT q.* FROM questions q JOIN attempt_questions aq ON aq.question_id = q.id "
        "WHERE aq.attempt_id = ? AND q.id = ?", (attempt_id, question_id),
    ).fetchone()
    if not q:
        raise ValueError("That question is not part of this quiz.")
    choices = jloads(q["choices"], [])
    if not (-1 <= chosen_index < len(choices)):
        raise ValueError("Pick one of the choices.")
    score = score_answer(dict(q), chosen_index)
    conn.execute(
        "INSERT OR IGNORE INTO answers(attempt_id, question_id, topic_id, chosen_index, score, answered_at) VALUES(?, ?, ?, ?, ?, ?)",
        (attempt_id, question_id, q["topic_id"], chosen_index, score, to_ts(now)),
    )
    conn.commit()
    return score, q


def finish_attempt(conn, attempt_id, now=None):
    now = now or utcnow()
    avg = conn.execute("SELECT AVG(score) s FROM answers WHERE attempt_id = ?", (attempt_id,)).fetchone()["s"] or 0.0
    conn.execute(
        "UPDATE quiz_attempts SET finished_at = ?, score = ? WHERE id = ? AND finished_at IS NULL",
        (to_ts(now), round(avg * 100, 1), attempt_id),
    )
    conn.commit()
    return round(avg * 100, 1)


def review_rows(conn, attempt_id):
    """Each answered question with the right answer, for the results page."""
    out = []
    for row in conn.execute(
        "SELECT q.*, a.chosen_index, a.score, t.name AS topic_name FROM answers a "
        "JOIN questions q ON q.id = a.question_id JOIN topics t ON t.id = a.topic_id "
        "WHERE a.attempt_id = ? ORDER BY a.id", (attempt_id,),
    ):
        d = dict(row)
        d["choices"] = jloads(row["choices"], [])
        out.append(d)
    return out
