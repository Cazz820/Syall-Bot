"""Topic mastery and exam readiness.

Mastery of a topic is the average of its answer scores, where an answer loses
half its weight every 14 days, so recent results matter more.
Readiness for an exam is the weighted average of mastery over the exam's topics.
"""
from datetime import date

from .db import jloads, to_ts, utcnow

HALF_LIFE_DAYS = 14.0
SOLID = 0.8
BRUSH_UP = 0.5


def label_for(mastery):
    if mastery is None:
        return "Untested"
    if mastery >= SOLID:
        return "Solid"
    if mastery >= BRUSH_UP:
        return "Brush up"
    return "Gap"


def _age_days(answered_at, as_of):
    from .db import from_ts

    return max(0.0, (as_of - from_ts(answered_at)).total_seconds() / 86400.0)


def topic_mastery(conn, class_id, as_of=None):
    """Return {topic_id: mastery 0..1 or None}, using only answers up to `as_of`."""
    as_of = as_of or utcnow()
    topics = [r["id"] for r in conn.execute("SELECT id FROM topics WHERE class_id = ?", (class_id,))]
    sums = {t: [0.0, 0.0] for t in topics}
    rows = conn.execute(
        "SELECT a.topic_id, a.score, a.answered_at FROM answers a "
        "JOIN quiz_attempts q ON q.id = a.attempt_id WHERE q.class_id = ? AND a.answered_at <= ?",
        (class_id, to_ts(as_of)),
    )
    for row in rows:
        if row["topic_id"] not in sums:
            continue
        weight = 0.5 ** (_age_days(row["answered_at"], as_of) / HALF_LIFE_DAYS)
        sums[row["topic_id"]][0] += row["score"] * weight
        sums[row["topic_id"]][1] += weight
    return {t: (s / w if w > 0 else None) for t, (s, w) in sums.items()}


def exam_topic_ids(conn, event):
    """Topics an event covers (all of the class's topics unless it lists some)."""
    listed = jloads(event["topic_ids"], None) if event is not None else None
    if listed:
        return [int(t) for t in listed]
    return [r["id"] for r in conn.execute("SELECT id FROM topics WHERE class_id = ?", (event["class_id"],))]


def readiness(conn, class_id, event=None, as_of=None):
    """Percent ready (0..100), or None if the class has no topics. Untested topics count as 0."""
    mastery = topic_mastery(conn, class_id, as_of)
    topics = {r["id"]: r["weight"] for r in conn.execute("SELECT id, weight FROM topics WHERE class_id = ?", (class_id,))}
    ids = exam_topic_ids(conn, event) if event is not None else list(topics)
    ids = [t for t in ids if t in topics]
    total = sum(topics[t] for t in ids)
    if not ids or total <= 0:
        return None
    value = sum(topics[t] * (mastery.get(t) or 0.0) for t in ids) / total
    return round(value * 100, 1)


def next_event(conn, class_id, today=None, kind=None):
    today = (today or date.today()).isoformat()
    sql = "SELECT * FROM events WHERE class_id = ? AND due_date >= ?"
    args = [class_id, today]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    sql += " ORDER BY due_date, id LIMIT 1"
    return conn.execute(sql, args).fetchone()


def tested_fraction(conn, class_id):
    mastery = topic_mastery(conn, class_id)
    return sum(1 for v in mastery.values() if v is not None), len(mastery)


def readiness_history(conn, class_id, event=None):
    """[(finished_at, readiness)] for each finished quiz, scored against the same target exam."""
    from .db import from_ts

    history = []
    for row in conn.execute(
        "SELECT id, kind, finished_at, score FROM quiz_attempts WHERE class_id = ? AND finished_at IS NOT NULL ORDER BY finished_at",
        (class_id,),
    ):
        history.append(
            {
                "attempt_id": row["id"],
                "kind": row["kind"],
                "finished_at": row["finished_at"],
                "quiz_score": row["score"],
                "readiness": readiness(conn, class_id, event, as_of=from_ts(row["finished_at"])),
            }
        )
    return history


def gap_report(conn, class_id, as_of=None):
    mastery = topic_mastery(conn, class_id, as_of)
    report = []
    for t in conn.execute("SELECT * FROM topics WHERE class_id = ? ORDER BY position, id", (class_id,)):
        m = mastery.get(t["id"])
        report.append(
            {
                "topic_id": t["id"],
                "name": t["name"],
                "weight": t["weight"],
                "mastery": None if m is None else round(m * 100),
                "label": label_for(m),
            }
        )
    return report
