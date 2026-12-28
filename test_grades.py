import io
import re

import pytest

from syllabus_bot import grades
from syllabus_bot.extractor import extract_with_rules


def item(title, weight, score=None):
    return {"event_id": 1, "title": title, "category_id": 1, "category": "x", "weight": weight, "score": score,
            "due_date": "2027-01-01", "placeholder": False}


# ---------------------------------------------------------------- reading the syllabus

def test_grading_weights_are_read_from_the_syllabus(sample_text):
    result = extract_with_rules(sample_text)
    assert {(g["name"], g["weight"]) for g in result["grading"]} == {
        ("Problem sets", 20.0), ("Midterm", 30.0), ("Valuation lab", 20.0), ("Final", 30.0)}


def test_grading_variants():
    assert grades.parse_grading("Grading\n- Homework: 20%\n- Exams (2): 50%\n- Project - 30%\n\nLate Policy\nNone") == [
        {"name": "Homework", "weight": 20.0}, {"name": "Exams", "weight": 50.0}, {"name": "Project", "weight": 30.0}]
    assert grades.parse_grading("Nothing about marks here") == []


def test_goal_parsing():
    assert grades.parse_goal("A-") == 90.0
    assert grades.parse_goal("91.5%") == 91.5
    assert grades.parse_goal("0") is None and grades.parse_goal("150") is None and grades.parse_goal("abc") is None
    assert grades.letter_for(92.9) == "A-" and grades.letter_for(40) == "F"


# ---------------------------------------------------------------- the math

def test_current_grade_uses_only_graded_work():
    r = grades.compute([item("HW", 20, 90), item("Mid", 30, 70), item("Final", 50)])
    assert r["current"] == pytest.approx(78.0)          # (18 + 21) / 50
    assert r["graded_weight"] == 50 and r["remaining_weight"] == 50
    assert r["worst_possible"] == pytest.approx(39.0) and r["best_possible"] == pytest.approx(89.0)


def test_needed_average_for_goal():
    r = grades.compute([item("HW", 20, 90), item("Mid", 30, 70), item("Final", 50)], goal=80)
    assert r["status"] == "reachable" and r["needed_avg"] == pytest.approx(82.0)   # (80 - 39) / 50


def test_goal_already_secured_and_out_of_reach():
    secured = grades.compute([item("A", 80, 100), item("B", 20)], goal=70)
    assert secured["status"] == "secured" and secured["needed_avg"] < 0
    out = grades.compute([item("A", 80, 40), item("B", 20)], goal=90)
    assert out["status"] == "out_of_reach" and out["best_possible"] == pytest.approx(52.0)


def test_everything_graded():
    r = grades.compute([item("A", 50, 90), item("B", 50, 70)], goal=80)
    assert r["status"] == "met" and r["final"] == 80.0
    assert grades.compute([item("A", 50, 90), item("B", 50, 70)], goal=85)["status"] == "missed"


def test_per_item_needed_matches_current_average_elsewhere():
    items = [item("HW", 20, 90), item("Mid", 30, 70), item("Final", 50)]
    rows = {r["title"]: r for r in grades.compute(items, goal=80)["rows"]}
    assert rows["Final"]["needed"] == pytest.approx(82.0)       # only open item
    two = grades.compute([item("HW", 20, 90), item("Mid", 30), item("Final", 50)], goal=80)
    mid = [r for r in two["rows"] if r["title"] == "Mid"][0]
    # current average is 90, so the rest of the grade is assumed to come in at 90
    assert mid["needed"] == pytest.approx((80 - 18 - 0.9 * 50) / 30 * 100, abs=0.1)


def test_weights_that_do_not_add_to_100_are_scaled():
    r = grades.compute([item("A", 40, 100), item("B", 40)], goal=90)
    assert r["total_weight"] == 80 and r["needed_avg"] == pytest.approx(80.0)    # 72 needed of 80 total, 40 earned


def test_category_with_no_dated_item_still_counts():
    cats = [{"id": 1, "name": "Final", "weight": 30}]
    rows = grades.build_items(cats, [])
    assert rows[0]["placeholder"] and rows[0]["weight"] == 30


# ---------------------------------------------------------------- the pages

def csrf(client, path="/"):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', client.get(path).get_data(as_text=True)).group(1)


def upload(client, sample_text):
    return client.post("/classes/upload", data={"csrf": csrf(client), "file": (io.BytesIO(sample_text.encode()), "s.txt")},
                       content_type="multipart/form-data")


def test_upload_creates_categories_and_links_items(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    import sqlite3
    conn = sqlite3.connect(app.config["DB_PATH"])
    conn.row_factory = sqlite3.Row
    linked = {r["title"]: r["name"] for r in conn.execute(
        "SELECT e.title, c.name FROM events e JOIN grade_categories c ON c.id = e.category_id")}
    assert linked.get("Midterm Exam 1") == "Midterm"
    assert linked.get("Final Exam") == "Final"
    assert linked.get("Problem Set 3") == "Problem sets"
    assert linked.get("Valuation Lab") == "Valuation lab"


def test_goal_and_scores_flow(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    page = client.get("/classes/1/grades").get_data(as_text=True)
    assert "Your grade goal" in page and "Midterm" in page
    token = csrf(client, "/classes/1/grades")
    assert client.post("/classes/1/grades/goal", data={"csrf": token, "goal": "A-"}).status_code == 302
    import re as _re
    ids = _re.findall(r'name="score_(\d+)"', page)
    assert ids
    data = {"csrf": token}
    for event_id in ids:
        data[f"score_{event_id}"] = ""
    data[f"score_{ids[0]}"] = "95"
    client.post("/classes/1/grades/scores", data=data)
    after = client.get("/classes/1/grades").get_data(as_text=True)
    assert "A- (90%)" in after and "95.0" in after
    assert "average of" in after or "locked in" in after or "out of reach" in after
    assert "Grade goal" in client.get("/classes/1").get_data(as_text=True)
    assert "Grade goal" in client.get("/classes/1/plan").get_data(as_text=True)


def test_bad_inputs_are_rejected(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/grades")
    client.post("/classes/1/grades/goal", data={"csrf": token, "goal": "Z"})
    assert "Pick a letter grade" in client.get("/classes/1/grades").get_data(as_text=True)
    client.post("/classes/1/grades/categories", data={"csrf": token, "action": "add", "name": "Bad", "weight": "-5"})
    assert "Give the category a name" in client.get("/classes/1/grades").get_data(as_text=True)
    ids = re.findall(r'name="score_(\d+)"', client.get("/classes/1/grades").get_data(as_text=True))
    client.post("/classes/1/grades/scores", data={"csrf": token, f"score_{ids[0]}": "banana"})
    assert "skipped" in client.get("/classes/1/grades").get_data(as_text=True)


def test_old_databases_get_the_new_columns(tmp_path):
    import sqlite3
    from syllabus_bot import db
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE classes (id INTEGER PRIMARY KEY, name TEXT NOT NULL, professor TEXT NOT NULL DEFAULT '',"
                       " term TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', outcomes TEXT NOT NULL DEFAULT '[]',"
                       " folder TEXT NOT NULL, created_at TEXT NOT NULL);"
                       "CREATE TABLE events (id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, title TEXT NOT NULL,"
                       " kind TEXT NOT NULL, due_date TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '', topic_ids TEXT);")
    conn.close()
    conn = db.connect(str(path))
    db.init_db(conn)
    assert {r["name"] for r in conn.execute("PRAGMA table_info(events)")} >= {"category_id", "score"}
    assert "goal_grade" in {r["name"] for r in conn.execute("PRAGMA table_info(classes)")}
