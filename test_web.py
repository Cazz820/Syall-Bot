import io
import re

import pytest

from conftest import FakeAI


def csrf(client, path="/"):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


def upload(client, sample_text, name=""):
    token = csrf(client)
    return client.post("/classes/upload", data={"csrf": token, "name": name,
                       "file": (io.BytesIO(sample_text.encode()), "syllabus.txt")}, content_type="multipart/form-data")


def test_posts_need_a_csrf_token(app):
    client = app.test_client()
    assert client.post("/classes/upload", data={}).status_code == 400
    assert client.get("/").status_code == 200


def test_upload_creates_class_folder_with_breakdown(app, sample_text):
    client = app.test_client()
    resp = upload(client, sample_text)
    assert resp.status_code == 302 and "/classes/1" in resp.headers["Location"]
    page = client.get("/classes/1").get_data(as_text=True)
    for expected in ("FIN 301", "Midterm Exam 1", "Problem Set 3", "Bond pricing", "Fundamentals of Corporate Finance",
                     "Calculate the present and future value", "Prof. Dana Whitfield"):
        assert expected in page, expected
    import os
    folder = os.path.join(app.config["DATA_DIR"], "classes")
    assert os.listdir(folder) and "1-fin-301" in os.listdir(folder)[0]
    assert os.listdir(os.path.join(folder, os.listdir(folder)[0]))   # the original file was saved there


def test_rejects_bad_files(app):
    client = app.test_client()
    token = csrf(client)
    resp = client.post("/classes/upload", data={"csrf": token, "file": (io.BytesIO(b"MZ"), "virus.exe")},
                       content_type="multipart/form-data", follow_redirects=True)
    assert "PDF, Word" in resp.get_data(as_text=True)
    resp = client.post("/classes/upload", data={"csrf": token, "file": (io.BytesIO(b""), "empty.txt")},
                       content_type="multipart/form-data", follow_redirects=True)
    assert "No text found" in resp.get_data(as_text=True)


def test_path_traversal_filename_is_neutralized(app, sample_text):
    client = app.test_client()
    token = csrf(client)
    client.post("/classes/upload", data={"csrf": token, "file": (io.BytesIO(sample_text.encode()), "../../evil.txt")},
                content_type="multipart/form-data")
    import os
    for root, _dirs, files in os.walk(app.config["DATA_DIR"]):
        assert os.path.abspath(root).startswith(os.path.abspath(app.config["DATA_DIR"]))
    assert not os.path.exists(os.path.join(os.path.dirname(app.config["DATA_DIR"]), "evil.txt"))


def test_html_in_syllabus_is_escaped(app):
    client = app.test_client()
    bad = "<script>alert(1)</script> 101\nFall 2026\nTopics\n- <b>Bold</b> idea here\n"
    upload(client, bad)
    page = client.get("/").get_data(as_text=True) + client.get("/classes/1").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_correct_a_date_and_topic(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1")
    client.post("/classes/1/events", data={"csrf": token, "title": "Surprise quiz", "kind": "quiz", "due_date": "2026-11-01"})
    assert "Surprise quiz" in client.get("/classes/1").get_data(as_text=True)
    client.post("/classes/1/events", data={"csrf": token, "title": "Broken", "kind": "exam", "due_date": "not-a-date"})
    assert "Broken" not in client.get("/classes/1").get_data(as_text=True)
    client.post("/classes/1/topics", data={"csrf": token, "name": "Options pricing"})
    assert "Options pricing" in client.get("/classes/1").get_data(as_text=True)


def test_self_rating_quiz_then_plan_flow(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/quiz")
    resp = client.post("/classes/1/quiz/start", data={"csrf": token, "kind": "starter"})
    attempt_url = resp.headers["Location"]
    for _ in range(20):
        page = client.get(attempt_url, follow_redirects=True)
        html = page.get_data(as_text=True)
        if "You scored" in html:
            break
        qid = re.search(r'name="question_id" value="(\d+)"', html).group(1)
        client.post(attempt_url, data={"csrf": token, "question_id": qid, "choice": "1"})
    assert "You scored 33%" in html
    assert "Gap report" in html and "Time value of money" in html
    resp = client.post("/classes/1/plan/build", data={"csrf": token}, follow_redirects=True)
    assert resp.status_code == 200
    assert "Your study plan" in resp.get_data(as_text=True)
    dash = client.get("/").get_data(as_text=True)
    assert "FIN 301" in dash


def test_ai_quiz_flow(make_app, sample_text):
    app = make_app()
    app.extensions["ai"] = FakeAI()
    client = app.test_client()
    # upload uses the AI path to read the syllabus: give it a canned extraction
    ai = app.extensions["ai"]
    orig = ai.complete_json

    def canned(system, user, max_tokens=4096):
        if "Read the syllabus" in user:
            return {"course_name": "FIN 301", "events": [{"title": "Midterm", "kind": "exam", "due_date": "2099-10-20"}],
                    "topics": [{"name": "Bond pricing", "summary": "Valuing bonds"}], "materials": [], "outcomes": []}
        return orig(system, user, max_tokens)
    ai.complete_json = canned
    upload(client, sample_text)
    token = csrf(client, "/classes/1/quiz")
    resp = client.post("/classes/1/quiz/start", data={"csrf": token, "kind": "starter"})
    html = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "about the topic?" in html and "I'm not sure yet" in html and "Quick check" in html


def test_reminder_settings_validation(app):
    client = app.test_client()
    token = csrf(client, "/reminders")
    resp = client.post("/settings", data={"csrf": token, "email": "not-an-email"}, follow_redirects=True)
    assert "does not look right" in resp.get_data(as_text=True)
    resp = client.post("/settings", data={"csrf": token, "email": "me@example.edu", "phone": "(555) 123-0123", "quiet_start": "23",
                                          "quiet_end": "7", "timezone": "Nowhere/Land", "study_days": ["0", "1"]}, follow_redirects=True)
    html = resp.get_data(as_text=True)
    assert "Saved." in html and "did not recognize that time zone" in html
    assert 'value="me@example.edu"' in html and 'value="5551230123"' in html


def test_document_upload_and_professor_page(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/professor")
    client.post("/classes/1/documents", data={"csrf": token, "kind": "rubric", "text": "Correct setup (20 pts)\nAccuracy - 30 points"})
    client.post("/classes/1/professor/profile", data={"csrf": token})
    html = client.get("/classes/1/professor").get_data(as_text=True)
    assert "Correct setup" in html and "20 pts" in html
    resp = client.post("/classes/1/professor/grade", data={"csrf": token, "text": "my work", "title": "PS3"}, follow_redirects=True)
    assert "not graded" in resp.get_data(as_text=True) and "API key" in resp.get_data(as_text=True)


def test_missing_class_is_404(app):
    assert app.test_client().get("/classes/99").status_code == 404
    assert app.test_client().get("/quiz/99").status_code == 404
