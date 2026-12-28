"""Settings page: color schemes, account preferences, bug reports, and the new sidebar and dashboard."""
import json
import os
from datetime import date, timedelta

from test_web import csrf, upload


def test_plum_is_the_default_theme(app):
    html = app.test_client().get("/").get_data(as_text=True)
    assert 'data-theme="plum"' in html and "Fascinate" in html and "Josefin+Sans" in html


def test_settings_page_has_all_cards(app):
    client = app.test_client()
    html = client.get("/settings").get_data(as_text=True)
    for expected in ("Settings", "Reminders", "Account and study preferences", "Color scheme", "Report a bug",
                     "Plum (current)", "Teal and orange", "Periwinkle", "Rose", "Ocean", "Forest", "Sage", "Teal"):
        assert expected in html, expected
    assert client.get("/reminders").status_code == 200   # the old address still works


def test_changing_and_rejecting_themes(app):
    client = app.test_client()
    token = csrf(client, "/settings")
    resp = client.post("/settings/theme", data={"csrf": token, "theme": "ocean"}, follow_redirects=True)
    html = resp.get_data(as_text=True)
    assert 'data-theme="ocean"' in html and "Ocean (current)" in html
    resp = client.post("/settings/theme", data={"csrf": token, "theme": "<script>"}, follow_redirects=True)
    assert 'data-theme="ocean"' in resp.get_data(as_text=True)      # unknown values are ignored
    assert "does not exist" in resp.get_data(as_text=True)


def test_account_preferences_save_and_drive_the_plan(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/settings")
    resp = client.post("/settings", data={"csrf": token, "display_name": "Sam Lee", "minutes_per_day": "90",
                                          "session_minutes": "30", "study_days": ["0", "1", "2", "3", "4"]}, follow_redirects=True)
    html = resp.get_data(as_text=True)
    assert 'value="Sam Lee"' in html and 'name="session_minutes" min="15" max="120" step="5" value="30"' in html
    from datetime import date, timedelta
    token = csrf(client, "/classes/1")
    soon = (date.today() + timedelta(days=12)).isoformat()   # the sample syllabus dates are in the past by now
    client.post("/classes/1/events", data={"csrf": token, "title": "Midterm 2", "kind": "exam", "due_date": soon})
    token = csrf(client, "/classes/1/plan")
    client.post("/classes/1/plan/build", data={"csrf": token})
    with app.app_context():
        from syllabus_bot.db import connect
        rows = connect(app.config["DB_PATH"]).execute("SELECT minutes FROM study_sessions WHERE kind = 'study'").fetchall()
    assert rows and max(r["minutes"] for r in rows) <= 30


def test_session_length_out_of_range_is_ignored(app):
    client = app.test_client()
    token = csrf(client, "/settings")
    html = client.post("/settings", data={"csrf": token, "session_minutes": "5000"}, follow_redirects=True).get_data(as_text=True)
    assert 'name="session_minutes" min="15" max="120" step="5" value="45"' in html


def test_bug_report_is_saved_locally(app):
    client = app.test_client()
    token = csrf(client, "/settings")
    resp = client.post("/settings/bug", data={"csrf": token, "kind": "Something is broken", "message": "The score did not update.",
                                             "include_page": "on"}, follow_redirects=True)
    assert "report was saved" in resp.get_data(as_text=True)
    path = os.path.join(app.config["DATA_DIR"], "bug_reports.jsonl")
    entry = json.loads(open(path, encoding="utf-8").read().strip().splitlines()[-1])
    assert entry["kind"] == "Something is broken" and entry["message"] == "The score did not update."
    resp = client.post("/settings/bug", data={"csrf": token, "kind": "x", "message": "hi"}, follow_redirects=True)
    assert "Tell us a little" in resp.get_data(as_text=True)         # too short: nothing saved
    assert len(open(path, encoding="utf-8").read().strip().splitlines()) == 1


def test_bug_report_needs_a_csrf_token(app):
    assert app.test_client().post("/settings/bug", data={"message": "hello there"}).status_code == 400


def test_sidebar_and_dashboard_after_upload(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    html = client.get("/").get_data(as_text=True)
    for expected in ("Class breakdown", "Quizzes", "Study plan", "Grades", "Professor mode", "Settings", "Class folders",
                     "Coming up", "Today's study session", "Start session", "Upload syllabus", "Recently reviewed", "Your semester"):
        assert expected in html, expected
    token = csrf(client, "/classes/1")
    soon = (date.today() + timedelta(days=2)).isoformat()
    client.post("/classes/1/events", data={"csrf": token, "title": "Quiz 9", "kind": "quiz", "due_date": soon})
    assert 'class="due red"' in client.get("/").get_data(as_text=True)
    page = client.get("/classes/1/grades").get_data(as_text=True)
    assert 'class="on"' in page and "Grades" in page


def test_pill_colors_follow_the_deadline():
    from datetime import date, timedelta
    from syllabus_bot.web import due_tone
    d = lambda n: (date.today() + timedelta(days=n)).isoformat()
    assert due_tone(d(2)) == "red" and due_tone(d(5)) == "orange" and due_tone(d(9)) == "yellow"
