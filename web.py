"""Web pages and form handlers."""
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   session, url_for)
from werkzeug.utils import secure_filename

from . import db, grades, planner, professor, progress, quiz, reminders
from .open_notebook import NotebookError
from .db import jloads, to_ts, utcnow
from .extractor import EVENT_KINDS, extract_syllabus
from .parsing import ACCEPT_ATTR, ParseError, extension_ok, extract_text, unsupported_message

bp = Blueprint("web", __name__)

DOC_KINDS = {
    "syllabus": "Syllabus",
    "notes": "Class notes, slides or readings",
    "rubric": "Grading rubric",
    "professor_writing": "Something the professor wrote",
    "reviews": "Student reviews (pasted by you)",
}


# ------------------------------------------------------------ plumbing

def get_db():
    if "db" not in g:
        g.db = db.connect(current_app.config["DB_PATH"])
    return g.db


@bp.teardown_app_request
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


@bp.before_app_request
def csrf_protect():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not secrets.compare_digest(sent, session["csrf"]):
            abort(400, "Your session expired. Go back, refresh the page, and try again.")


THEMES = [  # (key, label, dark side color, light accent color) shown as swatches on the Settings page
    ("teal", "Teal", "#0F6B63", "#E4F1EF"),
    ("sage", "Sage", "#7A6263", "#C6DEA6"),
    ("periwinkle", "Periwinkle", "#424874", "#A6B1E1"),
    ("forest", "Forest", "#1E352F", "#BEEF9E"),
    ("ocean", "Ocean", "#003459", "#00A8E8"),
    ("orange", "Teal and orange", "#001524", "#FF7D00"),
    ("rose", "Rose", "#5D2A42", "#FB6376"),
    ("plum", "Plum", "#482050", "#BD64AE"),
]
THEME_KEYS = {k for k, *_ in THEMES}
DEFAULT_THEME = "plum"


def theme_name():
    try:
        value = settings().get("theme", DEFAULT_THEME)
    except Exception:  # never let a theme lookup break a page
        value = DEFAULT_THEME
    return value if value in THEME_KEYS else DEFAULT_THEME


@bp.app_context_processor
def inject_globals():
    return {
        "csrf_token": session.get("csrf", ""),
        "accept_types": ACCEPT_ATTR,
        "ai_on": getattr(current_app.extensions["ai"], "available", False),
        "today": date.today(),
        "nav_classes": get_db().execute("SELECT id, name FROM classes ORDER BY name").fetchall(),
        "theme": theme_name(),
        "themes": THEMES,
        "nb_configured": current_app.extensions["notebook"].configured,
        "nb_online": current_app.extensions["notebook"].configured and request.endpoint == "web.reminders_page"
        and current_app.extensions["notebook"].health(),
    }


@bp.app_template_filter("nice_date")
def nice_date(value):
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return value
    return d.strftime("%a, %b ") + str(d.day)


@bp.app_template_filter("days_until")
def days_until(value):
    try:
        n = (date.fromisoformat(str(value)[:10]) - date.today()).days
    except ValueError:
        return ""
    return "today" if n == 0 else "tomorrow" if n == 1 else f"in {n} days" if n > 1 else f"{-n} days ago"


@bp.app_template_filter("due_tone")
def due_tone(value):
    """Color for a due-date pill: red within 3 days, orange within 6, yellow after that."""
    try:
        n = (date.fromisoformat(str(value)[:10]) - date.today()).days
    except ValueError:
        return "yellow"
    return "red" if n <= 3 else "orange" if n <= 6 else "yellow"


@bp.app_template_filter("length_label")
def length_label(minutes):
    """30 -> '30 minutes', 60 -> '1 hour', 90 -> '1.5 hours'."""
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        m = 60
    if m < 60:
        return f"{m} minutes"
    hours = m / 60
    if hours == 1:
        return "1 hour"
    return f"{hours:g} hours"


@bp.app_template_filter("nice_ts")
def nice_ts(value):
    if not value:
        return ""
    try:
        tz = db.get_tz(db.get_settings(get_db(), current_app.config["DEFAULT_TIMEZONE"])["timezone"])
        return db.from_ts(value).astimezone(tz).strftime("%b %d, %I:%M %p").replace(" 0", " ")
    except ValueError:
        return value


def settings():
    return db.get_settings(get_db(), current_app.config["DEFAULT_TIMEZONE"])


def get_class(class_id):
    row = get_db().execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if not row:
        abort(404)
    return row


def ai():
    return current_app.extensions["ai"]


def to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def class_folder(class_id, name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "class"
    folder = os.path.join(current_app.config["DATA_DIR"], "classes", f"{class_id}-{slug}")
    os.makedirs(folder, exist_ok=True)
    return folder


def save_document(class_id, kind, upload=None, filename="", text=None):
    """Store a file (or pasted text) in the class folder and record it."""
    conn = get_db()
    cls = get_class(class_id)
    if upload is not None:
        filename = secure_filename(upload.filename or "") or "upload.txt"
        if not extension_ok(filename):
            raise ParseError(unsupported_message(filename))
        data = upload.read()
        text = extract_text(filename, data)
    else:
        data = (text or "").encode("utf-8")
        filename = secure_filename(filename) or "notes.txt"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(cls["folder"], f"{stamp}-{filename}")
    with open(path, "wb") as fh:
        fh.write(data)
    cur = conn.execute(
        "INSERT INTO documents(class_id, kind, filename, path, text, created_at) VALUES(?, ?, ?, ?, ?, ?)",
        (class_id, kind, filename, path, text, to_ts(utcnow())),
    )
    conn.commit()
    return cur.lastrowid, text


def apply_extraction(class_id, result, replace=False):
    conn = get_db()
    if replace:
        for table in ("events", "materials", "topics", "grade_categories"):
            conn.execute(f"DELETE FROM {table} WHERE class_id = ?", (class_id,))
    conn.execute(
        "UPDATE classes SET name = ?, professor = ?, term = ?, summary = ?, outcomes = ? WHERE id = ?",
        (result["course_name"], result["professor"], result["term"], result["summary"], json.dumps(result["outcomes"]), class_id),
    )
    for e in result["events"]:
        conn.execute("INSERT INTO events(class_id, title, kind, due_date, notes) VALUES(?, ?, ?, ?, ?)",
                     (class_id, e["title"], e["kind"], e["due_date"], e["notes"]))
    for i, g in enumerate(result.get("grading") or []):
        conn.execute("INSERT INTO grade_categories(class_id, name, weight, position) VALUES(?, ?, ?, ?)",
                     (class_id, g["name"], g["weight"], i))
    for m in result["materials"]:
        conn.execute("INSERT INTO materials(class_id, name, kind) VALUES(?, ?, ?)", (class_id, m["name"], m["kind"]))
    for i, t in enumerate(result["topics"]):
        conn.execute("INSERT INTO topics(class_id, name, summary, position) VALUES(?, ?, ?, ?)", (class_id, t["name"], t["summary"], i))
    conn.commit()
    grades.link_events(conn, class_id)


# ------------------------------------------------------------ dashboard & upload

@bp.route("/")
def dashboard():
    conn = get_db()
    if not current_app.config.get("TESTING") and settings().get("tutorial_done") != "1":
        return redirect(url_for("web.welcome"))
    cards, upcoming = [], []
    for cls in conn.execute("SELECT * FROM classes ORDER BY name"):
        exam = progress.next_event(conn, cls["id"], kind="exam")
        nxt = progress.next_event(conn, cls["id"])
        ready = progress.readiness(conn, cls["id"], exam)
        tested, total = progress.tested_fraction(conn, cls["id"])
        gaps = [g_["name"] for g_ in progress.gap_report(conn, cls["id"]) if g_["label"] in ("Gap", "Brush up")][:2]
        cards.append({"cls": cls, "exam": exam, "next": nxt, "ready": ready, "tested": tested, "total": total, "gaps": gaps})
        for ev in conn.execute("SELECT * FROM events WHERE class_id = ? AND due_date >= ? ORDER BY due_date LIMIT 5",
                               (cls["id"], date.today().isoformat())):
            upcoming.append({"ev": ev, "class": cls["name"]})
    upcoming.sort(key=lambda u: u["ev"]["due_date"])
    todays = conn.execute(
        "SELECT s.*, c.name AS class_name FROM study_sessions s JOIN classes c ON c.id = s.class_id "
        "WHERE s.day = ? AND s.done = 0 ORDER BY s.id", (date.today().isoformat(),)
    ).fetchall()
    recent = recently_reviewed(conn)
    session_len = todays[0]["minutes"] if todays else int(
        db.get_settings(conn, current_app.config["DEFAULT_TIMEZONE"])["session_minutes"] or 45)
    return render_template("dashboard.html", session_len=session_len, cards=cards, upcoming=upcoming[:5], todays=todays, recent=recent,
                           first_class=cards[0]["cls"] if cards else None, page="dashboard")


def recently_reviewed(conn, limit=4):
    """The last few things the student did: finished study sessions, quizzes and practice feedback."""
    items = []
    for r in conn.execute(
        "SELECT s.title, s.minutes, s.day, c.name AS class_name, c.id AS class_id FROM study_sessions s "
        "JOIN classes c ON c.id = s.class_id WHERE s.done = 1 ORDER BY s.day DESC, s.id DESC LIMIT ?", (limit,)):
        items.append({"when": r["day"], "what": r["title"] or "Study session", "class": r["class_name"], "class_id": r["class_id"],
                      "type": f"Study session, {r['minutes']} min", "result": "Done", "tone": "solid", "link": "plan"})
    for r in conn.execute(
        "SELECT q.kind, q.finished_at, q.score, c.name AS class_name, c.id AS class_id FROM quiz_attempts q "
        "JOIN classes c ON c.id = q.class_id WHERE q.finished_at IS NOT NULL ORDER BY q.finished_at DESC LIMIT ?", (limit,)):
        pct = None if r["score"] is None else round(r["score"] * 100 if r["score"] <= 1 else r["score"])
        items.append({"when": str(r["finished_at"])[:10], "what": "Starter quiz" if r["kind"] == "starter" else "Practice quiz",
                      "class": r["class_name"], "class_id": r["class_id"], "type": "Quiz",
                      "result": "Taken" if pct is None else f"{pct}%", "tone": "untested" if pct is None else
                      ("solid" if pct >= 80 else "brush" if pct >= 50 else "gap"), "link": "quiz"})
    for r in conn.execute(
        "SELECT f.title, f.score, f.max_score, f.created_at, c.name AS class_name, c.id AS class_id FROM feedback f "
        "JOIN classes c ON c.id = f.class_id ORDER BY f.created_at DESC LIMIT ?", (limit,)):
        has = r["score"] is not None and r["max_score"]
        items.append({"when": str(r["created_at"])[:10], "what": r["title"] or "Practice work", "class": r["class_name"],
                      "class_id": r["class_id"], "type": "Professor feedback",
                      "result": f"{r['score']:g} / {r['max_score']:g}" if has else "Reviewed", "tone": "untested", "link": "professor"})
    items.sort(key=lambda i: i["when"], reverse=True)
    return items[:limit]


@bp.post("/classes/upload")
def upload_syllabus():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        flash("Choose a syllabus file first.", "error")
        return redirect(url_for("web.dashboard"))
    conn = get_db()
    name = (request.form.get("name") or "New class").strip()[:120]
    try:
        filename = secure_filename(upload.filename)
        if not extension_ok(filename):
            raise ParseError(unsupported_message(filename))
        text = extract_text(filename, upload.read())
        upload.seek(0)
    except ParseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("web.dashboard"))
    result = extract_syllabus(text, ai())
    if request.form.get("name"):  # keep the name the student typed
        result["course_name"] = name
    name = result["course_name"][:120]
    cur = conn.execute("INSERT INTO classes(name, folder, created_at) VALUES(?, '', ?)", (name, to_ts(utcnow())))
    class_id = cur.lastrowid
    folder = class_folder(class_id, name)
    conn.execute("UPDATE classes SET folder = ? WHERE id = ?", (folder, class_id))
    conn.commit()
    save_document(class_id, "syllabus", upload=upload)
    apply_extraction(class_id, result)
    note = "read with AI" if result["method"] == "ai" else "read with simple rules (add an API key for better results)"
    flash(f"Created a folder for {result['course_name']} ({note}). Check the details below.", "ok")
    return redirect(url_for("web.class_page", class_id=class_id))


# ------------------------------------------------------------ class breakdown

@bp.route("/classes/<int:class_id>")
def class_page(class_id):
    conn = get_db()
    cls = get_class(class_id)
    events = conn.execute("SELECT * FROM events WHERE class_id = ? ORDER BY due_date, id", (class_id,)).fetchall()
    materials = conn.execute("SELECT * FROM materials WHERE class_id = ? ORDER BY id", (class_id,)).fetchall()
    topics = conn.execute("SELECT * FROM topics WHERE class_id = ? ORDER BY position, id", (class_id,)).fetchall()
    docs = conn.execute("SELECT id, kind, filename, created_at FROM documents WHERE class_id = ? ORDER BY id", (class_id,)).fetchall()
    grade_info, _cats = grades.summarize(conn, class_id)
    return render_template("class.html", grade=grade_info, cls=cls, events=events, materials=materials, topics=topics, docs=docs,
                           outcomes=jloads(cls["outcomes"], []), event_kinds=EVENT_KINDS, doc_kinds=DOC_KINDS, page="class")


@bp.post("/classes/<int:class_id>/events")
def add_event(class_id):
    get_class(class_id)
    title = (request.form.get("title") or "").strip()[:90]
    kind = request.form.get("kind") if request.form.get("kind") in EVENT_KINDS else "other"
    try:
        due = date.fromisoformat(request.form.get("due_date", ""))
    except ValueError:
        flash("Enter the date as YYYY-MM-DD.", "error")
        return redirect(url_for("web.class_page", class_id=class_id))
    if not title:
        flash("Give the item a name.", "error")
    else:
        get_db().execute("INSERT INTO events(class_id, title, kind, due_date) VALUES(?, ?, ?, ?)", (class_id, title, kind, due.isoformat()))
        get_db().commit()
        grades.link_events(get_db(), class_id)
    return redirect(url_for("web.class_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/events/<int:event_id>")
def update_event(class_id, event_id):
    get_class(class_id)
    conn = get_db()
    if request.form.get("action") == "delete":
        conn.execute("DELETE FROM events WHERE id = ? AND class_id = ?", (event_id, class_id))
    else:
        try:
            due = date.fromisoformat(request.form.get("due_date", "")).isoformat()
        except ValueError:
            flash("Enter the date as YYYY-MM-DD.", "error")
            return redirect(url_for("web.class_page", class_id=class_id))
        kind = request.form.get("kind") if request.form.get("kind") in EVENT_KINDS else "other"
        title = (request.form.get("title") or "").strip()[:90] or "Untitled"
        conn.execute("UPDATE events SET title = ?, kind = ?, due_date = ? WHERE id = ? AND class_id = ?", (title, kind, due, event_id, class_id))
    conn.commit()
    return redirect(url_for("web.class_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/topics")
def add_topic(class_id):
    get_class(class_id)
    name = (request.form.get("name") or "").strip()[:90]
    if name:
        conn = get_db()
        pos = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 p FROM topics WHERE class_id = ?", (class_id,)).fetchone()["p"]
        conn.execute("INSERT INTO topics(class_id, name, summary, position) VALUES(?, ?, ?, ?)",
                     (class_id, name, (request.form.get("summary") or "")[:300], pos))
        conn.commit()
    return redirect(url_for("web.class_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/topics/<int:topic_id>")
def update_topic(class_id, topic_id):
    get_class(class_id)
    conn = get_db()
    if request.form.get("action") == "delete":
        conn.execute("DELETE FROM topics WHERE id = ? AND class_id = ?", (topic_id, class_id))
    else:
        try:
            weight = max(0.1, min(5.0, float(request.form.get("weight", "1"))))
        except ValueError:
            weight = 1.0
        name = (request.form.get("name") or "").strip()[:90]
        if name:
            conn.execute("UPDATE topics SET name = ?, weight = ? WHERE id = ? AND class_id = ?", (name, weight, topic_id, class_id))
    conn.commit()
    return redirect(url_for("web.class_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/delete")
def delete_class(class_id):
    get_class(class_id)
    get_db().execute("DELETE FROM classes WHERE id = ?", (class_id,))
    get_db().commit()
    flash("Class removed. Its uploaded files stay in the data folder until you delete them.", "ok")
    return redirect(url_for("web.dashboard"))


@bp.post("/classes/<int:class_id>/documents")
def add_document(class_id):
    get_class(class_id)
    kind = request.form.get("kind")
    if kind not in DOC_KINDS:
        abort(400)
    try:
        pasted = (request.form.get("text") or "").strip()
        upload = request.files.get("file")
        if upload and upload.filename:
            save_document(class_id, kind, upload=upload)
        elif pasted:
            save_document(class_id, kind, filename=f"{kind}.txt", text=pasted)
        else:
            flash("Choose a file or paste some text.", "error")
            return redirect(request.referrer or url_for("web.class_page", class_id=class_id))
    except ParseError as exc:
        flash(str(exc), "error")
        return redirect(request.referrer or url_for("web.class_page", class_id=class_id))
    if kind == "notes":
        # Questions nobody has answered yet were written without this material; let them be rewritten from it.
        get_db().execute("DELETE FROM questions WHERE class_id = ? AND source = 'ai' "
                         "AND id NOT IN (SELECT question_id FROM answers)", (class_id,))
        get_db().commit()
        flash("Added. New quizzes will draw on this material.", "ok")
    else:
        flash("Added to this class folder.", "ok")
    return redirect(request.form.get("next") or url_for("web.class_page", class_id=class_id))


# ------------------------------------------------------------ quizzes

@bp.route("/classes/<int:class_id>/quiz")
def quiz_home(class_id):
    conn = get_db()
    cls = get_class(class_id)
    exam = progress.next_event(conn, class_id, kind="exam")
    history = progress.readiness_history(conn, class_id, exam)
    return render_template("quiz_home.html", cls=cls, history=history, gaps=progress.gap_report(conn, class_id),
                           topic_count=conn.execute("SELECT COUNT(*) c FROM topics WHERE class_id = ?", (class_id,)).fetchone()["c"],
                           page="quiz")


@bp.post("/classes/<int:class_id>/quiz/start")
def quiz_start(class_id):
    get_class(class_id)
    kind = "practice" if request.form.get("kind") == "practice" else "starter"
    try:
        attempt_id = quiz.start_attempt(get_db(), ai(), class_id, kind=kind, per_topic=2)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("web.class_page", class_id=class_id))
    return redirect(url_for("web.quiz_take", attempt_id=attempt_id))


def get_attempt(attempt_id):
    row = get_db().execute("SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,)).fetchone()
    if not row:
        abort(404)
    return row


@bp.route("/quiz/<int:attempt_id>", methods=["GET", "POST"])
def quiz_take(attempt_id):
    conn = get_db()
    attempt = get_attempt(attempt_id)
    cls = get_class(attempt["class_id"])
    if attempt["finished_at"]:
        return redirect(url_for("web.quiz_result", attempt_id=attempt_id))
    if request.method == "POST":
        qid = to_int(request.form.get("question_id"))
        choice = to_int(request.form.get("choice"))
        if qid is None or choice is None:
            flash("Pick an answer first.", "error")
        else:
            try:
                quiz.record_answer(conn, attempt_id, qid, choice)
            except ValueError as exc:
                flash(str(exc), "error")
        return redirect(url_for("web.quiz_take", attempt_id=attempt_id))
    question = quiz.next_question(conn, attempt_id)
    if question is None:
        quiz.finish_attempt(conn, attempt_id)
        return redirect(url_for("web.quiz_result", attempt_id=attempt_id))
    done, total = quiz.attempt_progress(conn, attempt_id)
    topic = conn.execute("SELECT name FROM topics WHERE id = ?", (question["topic_id"],)).fetchone()
    return render_template("quiz_question.html", cls=cls, attempt=attempt, q=question, done=done, total=total,
                           topic=topic["name"] if topic else "", page="quiz")


@bp.route("/quiz/<int:attempt_id>/result")
def quiz_result(attempt_id):
    conn = get_db()
    attempt = get_attempt(attempt_id)
    if not attempt["finished_at"]:
        return redirect(url_for("web.quiz_take", attempt_id=attempt_id))
    cls = get_class(attempt["class_id"])
    exam = progress.next_event(conn, cls["id"], kind="exam")
    as_of = db.from_ts(attempt["finished_at"])
    now_report = progress.gap_report(conn, cls["id"], as_of)
    prev = conn.execute(
        "SELECT * FROM quiz_attempts WHERE class_id = ? AND finished_at IS NOT NULL AND finished_at < ? ORDER BY finished_at DESC LIMIT 1",
        (cls["id"], attempt["finished_at"]),
    ).fetchone()
    prev_report = {r["topic_id"]: r for r in progress.gap_report(conn, cls["id"], db.from_ts(prev["finished_at"]))} if prev else {}
    for row in now_report:
        old = prev_report.get(row["topic_id"])
        row["before"] = old["mastery"] if old else None
    return render_template(
        "quiz_result.html", cls=cls, attempt=attempt, report=now_report, prev=prev, exam=exam,
        ready=progress.readiness(conn, cls["id"], exam, as_of=as_of),
        ready_before=progress.readiness(conn, cls["id"], exam, as_of=db.from_ts(prev["finished_at"])) if prev else None,
        review=quiz.review_rows(conn, attempt_id), page="quiz",
        passages=_weak_passages(conn, cls["id"], now_report),
    )


# ------------------------------------------------------------ study plan

@bp.route("/classes/<int:class_id>/plan")
def plan_page(class_id):
    conn = get_db()
    cls = get_class(class_id)
    exam = progress.next_event(conn, class_id, kind="exam")
    ready = progress.readiness(conn, class_id, exam)
    sessions = conn.execute(
        "SELECT s.*, t.name AS topic_name FROM study_sessions s LEFT JOIN topics t ON t.id = s.topic_id "
        "WHERE s.class_id = ? AND s.day >= ? ORDER BY s.day, s.id",
        (class_id, (date.today() - timedelta(days=1)).isoformat()),
    ).fetchall()
    by_day = {}
    for s in sessions:
        by_day.setdefault(s["day"], []).append(s)
    history = progress.readiness_history(conn, class_id, exam)
    points = [h for h in history if h["readiness"] is not None]
    days = list(by_day.items())
    grade_info, _cats = grades.summarize(conn, class_id)
    return render_template("plan.html", grade=grade_info, cls=cls, exam=exam, ready=ready, soon=days[:14], later=days[14:], has_plan=bool(days),
                           history=points, settings=settings(), page="plan")


@bp.post("/classes/<int:class_id>/plan/build")
def plan_build(class_id):
    get_class(class_id)
    s = settings()
    days = {int(d) for d in s["study_days"].split(",") if d.strip().isdigit()}
    sessions = planner.build_plan(get_db(), class_id, minutes_per_day=int(s["minutes_per_day"]), allowed_weekdays=days,
                                  session_minutes=max(15, min(120, int(s["session_minutes"] or 45))))
    planner.save_plan(get_db(), class_id, sessions)
    flash(f"Built a plan with {len(sessions)} sessions." if sessions else
          "No upcoming exams or deadlines to plan for. Add dates on the class page.", "ok" if sessions else "error")
    return redirect(url_for("web.plan_page", class_id=class_id))


@bp.post("/sessions/<int:session_id>/done")
def session_done(session_id):
    conn = get_db()
    row = conn.execute("SELECT class_id, done FROM study_sessions WHERE id = ?", (session_id,)).fetchone()
    if not row:
        abort(404)
    conn.execute("UPDATE study_sessions SET done = ? WHERE id = ?", (0 if row["done"] else 1, session_id))
    conn.commit()
    return redirect(request.referrer or url_for("web.plan_page", class_id=row["class_id"]))


# ------------------------------------------------------------ grades

def _grade_page_data(class_id):
    conn = get_db()
    info, cats = grades.summarize(conn, class_id)
    return info, cats


@bp.route("/classes/<int:class_id>/grades")
def grades_page(class_id):
    cls = get_class(class_id)
    info, cats = _grade_page_data(class_id)
    return render_template("grades.html", cls=cls, grade=info, cats=cats, letters=grades.LETTER_CUTOFFS, page="grades")


@bp.post("/classes/<int:class_id>/grades/goal")
def grades_goal(class_id):
    get_class(class_id)
    raw = (request.form.get("goal") or request.form.get("custom_goal") or "").strip()
    if request.form.get("custom_goal", "").strip():
        raw = request.form["custom_goal"].strip()
    if not raw or request.form.get("action") == "clear":
        goal = None
    else:
        goal = grades.parse_goal(raw)
        if goal is None:
            flash("Pick a letter grade or type a number from 1 to 100.", "error")
            return redirect(url_for("web.grades_page", class_id=class_id))
    get_db().execute("UPDATE classes SET goal_grade = ? WHERE id = ?", (goal, class_id))
    get_db().commit()
    return redirect(url_for("web.grades_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/grades/scores")
def grades_scores(class_id):
    get_class(class_id)
    conn = get_db()
    bad = 0
    for e in conn.execute("SELECT id FROM events WHERE class_id = ?", (class_id,)).fetchall():
        key = f"score_{e['id']}"
        if key in request.form:
            raw = request.form[key].strip().replace("%", "")
            if raw == "":
                score = None
            else:
                try:
                    score = float(raw)
                except ValueError:
                    bad += 1
                    continue
                if not 0 <= score <= 150:
                    bad += 1
                    continue
            conn.execute("UPDATE events SET score = ? WHERE id = ?", (score, e["id"]))
        ckey = f"cat_{e['id']}"
        if ckey in request.form:
            cid = to_int(request.form[ckey])
            if cid is not None:
                ok = conn.execute("SELECT 1 FROM grade_categories WHERE id = ? AND class_id = ?", (cid, class_id)).fetchone()
                cid = cid if ok else None
            conn.execute("UPDATE events SET category_id = ? WHERE id = ?", (cid, e["id"]))
    conn.commit()
    if bad:
        flash(f"{bad} score(s) were skipped. Enter a number from 0 to 150, or leave the box empty.", "error")
    else:
        flash("Grades saved.", "ok")
    return redirect(url_for("web.grades_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/grades/categories")
def grades_categories(class_id):
    get_class(class_id)
    conn = get_db()
    action = request.form.get("action", "save")
    cat_id = to_int(request.form.get("cat_id"))
    if action == "delete" and cat_id is not None:
        conn.execute("DELETE FROM grade_categories WHERE id = ? AND class_id = ?", (cat_id, class_id))
    else:
        name = (request.form.get("name") or "").strip()[:60]
        try:
            weight = float(request.form.get("weight", ""))
        except ValueError:
            weight = -1
        if not name or not 0 < weight <= 100:
            flash("Give the category a name and a weight between 1 and 100.", "error")
            return redirect(url_for("web.grades_page", class_id=class_id))
        if action == "add":
            pos = conn.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM grade_categories WHERE class_id = ?", (class_id,)).fetchone()[0]
            conn.execute("INSERT INTO grade_categories(class_id, name, weight, position) VALUES(?, ?, ?, ?)", (class_id, name, weight, pos))
        elif cat_id is not None:
            conn.execute("UPDATE grade_categories SET name = ?, weight = ? WHERE id = ? AND class_id = ?", (name, weight, cat_id, class_id))
    conn.commit()
    grades.link_events(conn, class_id)
    return redirect(url_for("web.grades_page", class_id=class_id))


# ------------------------------------------------------------ professor mode

def _weak_passages(conn, class_id, report):
    """For topics that still look weak, pull matching passages from the student's own material."""
    out = []
    for row in report:
        if row["mastery"] is not None and row["mastery"] >= 80:
            continue
        topic = conn.execute("SELECT * FROM topics WHERE id = ?", (row["topic_id"],)).fetchone()
        parts = quiz.find_excerpts(conn, class_id, topic, limit=900, max_parts=2) if topic else []
        if parts:
            out.append({"name": row["name"], "parts": parts})
    return out


@bp.route("/classes/<int:class_id>/professor")
def professor_page(class_id):
    conn = get_db()
    cls = get_class(class_id)
    sources = professor.gather_sources(conn, class_id)
    feedback = conn.execute("SELECT * FROM feedback WHERE class_id = ? ORDER BY id DESC", (class_id,)).fetchall()
    items = []
    for f in feedback:
        d = dict(f)
        d["rubric"] = jloads(f["rubric"], [])
        items.append(d)
    return render_template("professor.html", cls=cls, profile=professor.load_profile(conn, class_id), sources=sources,
                           feedback=items, doc_kinds=DOC_KINDS, page="professor")


@bp.post("/classes/<int:class_id>/professor/profile")
def professor_profile(class_id):
    get_class(class_id)
    try:
        _, method = professor.build_profile(get_db(), ai(), class_id)
        flash("Style profile updated" + (" using AI." if method == "ai" else " with simple rules (an API key gives a richer profile)."), "ok")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("web.professor_page", class_id=class_id))


@bp.post("/classes/<int:class_id>/professor/grade")
def professor_grade(class_id):
    get_class(class_id)
    upload = request.files.get("file")
    pasted = (request.form.get("text") or "").strip()
    title = (request.form.get("title") or "").strip() or "Practice submission"
    try:
        if upload and upload.filename:
            doc_id, text = save_document(class_id, "submission", upload=upload)
            title = request.form.get("title") or upload.filename
        elif pasted:
            doc_id, text = save_document(class_id, "submission", filename="pasted-answer.txt", text=pasted)
        else:
            flash("Upload your work or paste it first.", "error")
            return redirect(url_for("web.professor_page", class_id=class_id))
        professor.grade_submission(get_db(), ai(), class_id, title, text, document_id=doc_id)
    except ParseError as exc:
        flash(str(exc), "error")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception:
        current_app.logger.exception("Grading failed")
        flash("The AI service had a problem. Try again in a moment.", "error")
    return redirect(url_for("web.professor_page", class_id=class_id))


# ------------------------------------------------------------ reminders & settings

BUG_KINDS = ["Something is broken", "Something is confusing", "The syllabus was read wrong", "A date or grade is wrong", "Other"]


@bp.route("/settings")
@bp.route("/reminders")
def reminders_page():
    conn = get_db()
    s = settings()
    cfg = current_app.config
    pending = conn.execute(
        "SELECT r.*, c.name AS class_name FROM reminders r LEFT JOIN classes c ON c.id = r.class_id "
        "WHERE r.status = 'pending' ORDER BY r.send_at LIMIT 20"
    ).fetchall()
    outbox = conn.execute(
        "SELECT r.*, c.name AS class_name FROM reminders r LEFT JOIN classes c ON c.id = r.class_id "
        "WHERE r.status != 'pending' ORDER BY r.sent_at DESC LIMIT 20"
    ).fetchall()
    return render_template(
        "settings.html", s=s, pending=pending, outbox=outbox, page="settings", bug_kinds=BUG_KINDS,
        email_live=reminders.EmailSender(cfg).configured, sms_live=reminders.SmsSender(cfg).configured,
        channels=reminders.active_channels(s),
    )


@bp.post("/settings")
def save_settings():
    f = request.form
    updates = {
        "email": (f.get("email") or "").strip()[:200],
        "phone": re.sub(r"[^\d+]", "", f.get("phone") or "")[:20],
        "sms_opt_in": "1" if f.get("sms_opt_in") else "0",
        "remind_due": "1" if f.get("remind_due") else "0",
        "remind_sessions": "1" if f.get("remind_sessions") else "0",
        "remind_nudges": "1" if f.get("remind_nudges") else "0",
        "display_name": (f.get("display_name") or "").strip()[:80],
    }
    session_len = to_int(f.get("session_minutes"))
    if session_len is not None and 15 <= session_len <= 120:
        updates["session_minutes"] = session_len
    if updates["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", updates["email"]):
        flash("That email address does not look right.", "error")
        return redirect(url_for("web.reminders_page"))
    for key, lo, hi in (("quiet_start", 0, 23), ("quiet_end", 0, 23), ("minutes_per_day", 15, 480)):
        v = to_int(f.get(key))
        if v is not None and lo <= v <= hi:
            updates[key] = v
    days = [d for d in f.getlist("study_days") if d in "0123456"]
    if days:
        updates["study_days"] = ",".join(days)
    tz = (f.get("timezone") or "").strip()
    if tz and (tz.upper() == "UTC" or db.get_tz(tz) is not db.UTC):
        updates["timezone"] = tz
    elif tz:
        flash("I did not recognize that time zone, so I kept the old one. Use a name like America/New_York.", "error")
    db.set_settings(get_db(), updates)
    reminders.generate_reminders(get_db(), settings())
    flash("Saved.", "ok")
    return redirect(url_for("web.reminders_page"))


@bp.post("/reminders/run")
def reminders_run():
    conn = get_db()
    made = reminders.generate_reminders(conn, settings())
    counts = reminders.deliver_due(conn, current_app.config)
    flash(f"Checked reminders: {made} scheduled, {counts['sent']} sent, {counts['outbox']} saved to the outbox, "
          f"{counts['deferred']} waiting for quiet hours to end.", "ok")
    return redirect(url_for("web.reminders_page"))


@bp.post("/settings/theme")
def save_theme():
    choice = (request.form.get("theme") or "").strip()
    if choice not in THEME_KEYS:
        flash("That color scheme does not exist.", "error")
    else:
        db.set_settings(get_db(), {"theme": choice})
        flash("Color scheme changed.", "ok")
    return redirect(url_for("web.reminders_page") + "#appearance")


@bp.post("/settings/bug")
def report_bug():
    """Save a bug report on this computer. Nothing is sent anywhere."""
    f = request.form
    kind = f.get("kind") if f.get("kind") in BUG_KINDS else "Other"
    message = (f.get("message") or "").strip()[:2000]
    if len(message) < 5:
        flash("Tell us a little about what happened so the report is useful.", "error")
        return redirect(url_for("web.reminders_page") + "#bug")
    entry = {"at": datetime.now().isoformat(timespec="seconds"), "kind": kind, "message": message,
             "page": (request.referrer or "")[:300] if f.get("include_page") else ""}
    os.makedirs(current_app.config["DATA_DIR"], exist_ok=True)
    with open(os.path.join(current_app.config["DATA_DIR"], "bug_reports.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    flash("Thanks. Your report was saved in the data folder (bug_reports.jsonl).", "ok")
    return redirect(url_for("web.reminders_page") + "#bug")


# ------------------------------------------------------------ ask about this class (Open Notebook)

def notebook_client():
    return current_app.extensions["notebook"]


def _remember(conn, key, value):
    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))
    conn.commit()


def _ensure_notebook(conn, cls):
    """Create the class's notebook and upload its syllabus once; remember the ids in settings."""
    nb = notebook_client()
    key_nb, key_src = f"on_notebook_{cls['id']}", f"on_source_{cls['id']}"
    cfg = settings()
    notebook_id, source_id = cfg.get(key_nb), cfg.get(key_src)
    if not notebook_id:
        notebook_id = nb.create_notebook(cls["name"], "Created by Sylla-bot")
        _remember(conn, key_nb, notebook_id)
    if not source_id:
        row = conn.execute("SELECT text FROM documents WHERE class_id = ? AND kind = 'syllabus' ORDER BY id LIMIT 1",
                           (cls["id"],)).fetchone()
        if not row or not row["text"].strip():
            raise NotebookError("This class has no syllabus text to send.")
        source_id = nb.add_text_source(notebook_id, f"{cls['name']} syllabus", row["text"])
        _remember(conn, key_src, source_id)
    return notebook_id, source_id


@bp.route("/classes/<int:class_id>/ask", methods=["GET", "POST"])
def ask_page(class_id):
    conn = get_db()
    cls = get_class(class_id)
    nb = notebook_client()
    question = answer = error = ""
    if request.method == "POST":
        question = (request.form.get("question") or "").strip()[:500]
        if len(question) < 3:
            error = "Type a question first."
        else:
            try:
                notebook_id, source_id = _ensure_notebook(conn, cls)
                answer = nb.ask(notebook_id, [source_id], question)
            except NotebookError as exc:
                error = str(exc)
    online = nb.configured and nb.health()
    return render_template("ask.html", cls=cls, configured=nb.configured, online=online, question=question,
                           answer=answer, error=error, page="ask")


# ------------------------------------------------------------ first-run tutorial

TUTORIAL_STEPS = ["Welcome", "Add your syllabus", "Study with it", "Turn on AI", "Privacy"]


@bp.get("/welcome")
def welcome():
    step = max(1, min(len(TUTORIAL_STEPS), to_int(request.args.get("step")) or 1))
    ai = current_app.extensions["ai"]
    cfg = current_app.config
    return render_template(
        "welcome.html", step=step, steps=TUTORIAL_STEPS, page="welcome",
        ai_provider=getattr(ai, "provider", "") if getattr(ai, "available", False) else "",
        ollama_model=cfg.get("OLLAMA_MODEL", ""), claude_model=cfg.get("ANTHROPIC_MODEL", ""),
    )


@bp.post("/welcome/done")
def welcome_done():
    db.set_settings(get_db(), {"tutorial_done": "1"})
    return redirect(url_for("web.dashboard"))


@bp.post("/welcome/test-ai")
def welcome_test_ai():
    """Send one tiny message to the connected AI so the student can see that it works."""
    from .ai import AIError

    ai = current_app.extensions["ai"]
    if not getattr(ai, "available", False):
        flash("No AI is connected yet. Follow the steps below, restart Sylla-bot, then test again.", "error")
    else:
        try:
            if hasattr(ai, "complete"):
                ai.complete("Reply with the single word OK.", "Say OK.", max_tokens=20)
            else:  # Open Notebook only offers the JSON call
                ai.complete_json("Reply with {\"ok\": true}.", "Go.", max_tokens=50)
            flash(f"Connected. {ai.provider} answered, so the AI features are ready.", "ok")
        except (AIError, NotImplementedError, AttributeError) as exc:
            flash(f"The AI did not answer: {exc}", "error")
    return redirect(url_for("web.welcome", step=4))
