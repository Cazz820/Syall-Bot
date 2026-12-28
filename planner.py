"""Build a study schedule backward from each exam date.

Rules, in plain English:
- Study days run from today (or tomorrow if today is used up) to the day before each exam.
- The last two days before an exam are kept for review.
- Topics with the biggest gap (weight x (1 - mastery)) get the most minutes.
- Homework and project deadlines get one work block the day before they are due.
- Days never hold more than the daily minutes you chose (work blocks may overflow).
"""
from datetime import date, timedelta

from .progress import exam_topic_ids, topic_mastery

SESSION_MINUTES = 45
REVIEW_DAYS = 2
WORK_BLOCK = 60
MIN_BLOCK = 15


def _study_days(start, end, allowed_weekdays):
    day = start
    while day <= end:
        if day.weekday() in allowed_weekdays:
            yield day
        day += timedelta(days=1)


def _split(minutes, block):
    chunks = []
    while minutes > 0:
        take = min(block, minutes)
        if take < MIN_BLOCK and chunks:
            chunks[-1] += take
        else:
            chunks.append(take)
        minutes -= take
    return chunks


def build_plan(conn, class_id, today=None, minutes_per_day=45, allowed_weekdays=None, session_minutes=SESSION_MINUTES):
    """Return a list of session dicts (not yet saved)."""
    today = today or date.today()
    allowed = set(allowed_weekdays if allowed_weekdays is not None else range(7))
    mastery = topic_mastery(conn, class_id)
    weights = {r["id"]: r["weight"] for r in conn.execute("SELECT id, weight FROM topics WHERE class_id = ?", (class_id,))}
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM topics WHERE class_id = ?", (class_id,))}
    capacity = {}
    sessions = []

    def free(day):
        return minutes_per_day - capacity.get(day, 0)

    def place(day, topic_id, event, minutes, kind, title):
        capacity[day] = capacity.get(day, 0) + minutes
        sessions.append({"class_id": class_id, "topic_id": topic_id, "event_id": event["id"] if event else None,
                         "day": day.isoformat(), "minutes": minutes, "kind": kind, "title": title})

    events = conn.execute(
        "SELECT * FROM events WHERE class_id = ? AND due_date >= ? ORDER BY due_date, id", (class_id, today.isoformat())
    ).fetchall()

    for event in events:
        due = date.fromisoformat(event["due_date"])
        if event["kind"] in ("exam", "quiz"):
            last_day = due - timedelta(days=1)
            days = list(_study_days(today, last_day, allowed))
            if not days:
                continue
            topic_ids = [t for t in exam_topic_ids(conn, event) if t in weights]
            needs = {t: weights[t] * (1 - (mastery.get(t) or 0.0)) for t in topic_ids}
            if not any(v > 0 for v in needs.values()):
                needs = {t: weights[t] * 0.2 for t in topic_ids}
            review_days = days[-REVIEW_DAYS:] if len(days) > REVIEW_DAYS + 1 else []
            study_days = [d for d in days if d not in review_days]

            # Study blocks, weakest topics first, interleaved so gaps repeat before the exam.
            budget = sum(max(free(d), 0) for d in study_days)
            total_need = sum(needs.values()) or 1.0
            queues = []
            for t in sorted(needs, key=lambda k: -needs[k]):
                minutes = int(round(budget * needs[t] / total_need / 5.0)) * 5
                queues.append([t, _split(minutes, session_minutes)])
            order = []
            while any(q[1] for q in queues):
                for q in queues:
                    if q[1]:
                        order.append((q[0], q[1].pop(0)))
            for topic_id, minutes in order:
                for day in study_days:
                    if free(day) >= minutes:
                        place(day, topic_id, event, minutes, "study", f"Study: {names[topic_id]}")
                        break

            # Review blocks on the last days: weakest topics first.
            weakest = sorted(needs, key=lambda k: -needs[k])
            for i, day in enumerate(review_days):
                room = free(day)
                if room < MIN_BLOCK:
                    continue
                if i == len(review_days) - 1:
                    place(day, None, event, min(room, 30), "review", f"Light review before {event['title']}")
                else:
                    place(day, weakest[0] if weakest else None, event, min(room, session_minutes), "review",
                          f"Practice quiz and review: {names.get(weakest[0], 'all topics') if weakest else 'all topics'}")
        elif event["kind"] in ("homework", "project"):
            day = due - timedelta(days=1)
            while day >= today and day.weekday() not in allowed:
                day -= timedelta(days=1)
            if day < today:
                day = today
            place(day, None, event, WORK_BLOCK, "work", f"Work on {event['title']}")
    sessions.sort(key=lambda s: (s["day"], s["kind"] != "work"))
    return sessions


def save_plan(conn, class_id, sessions, today=None):
    """Replace future, unfinished sessions with a fresh plan."""
    today = (today or date.today()).isoformat()
    conn.execute("DELETE FROM study_sessions WHERE class_id = ? AND done = 0 AND day >= ?", (class_id, today))
    for s in sessions:
        conn.execute(
            "INSERT INTO study_sessions(class_id, topic_id, event_id, day, minutes, kind, title) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (s["class_id"], s["topic_id"], s["event_id"], s["day"], s["minutes"], s["kind"], s["title"]),
        )
    conn.commit()
    return len(sessions)
