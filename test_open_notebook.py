"""Open Notebook connector, tested against a stand-in for its API (not the real program)."""
import requests

from syllabus_bot.open_notebook import NotebookError, OpenNotebook
from test_web import csrf, upload


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}

    def json(self):
        return self._body


class FakeAPI:
    """Mimics the documented Open Notebook endpoints and records every call."""

    def __init__(self, password="", down=False):
        self.password, self.down, self.calls = password, down, []

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def request(self, method, url, headers=None, timeout=None, json=None):
        if self.down:
            raise requests.ConnectionError("down")
        path = url.split("5055", 1)[1]
        self.calls.append((method, path, json))
        if path == "/health":
            return FakeResp(200, {"status": "healthy"})
        if self.password and (headers or {}).get("Authorization") != f"Bearer {self.password}":
            return FakeResp(401)
        if path == "/api/notebooks":
            return FakeResp(200, {"id": "notebook:1"})
        if path == "/api/sources/json":
            return FakeResp(200, {"id": "source:1"})
        if path == "/api/chat/sessions":
            return FakeResp(200, {"id": "chat_session:1"})
        if path == "/api/chat/context":
            return FakeResp(200, {"context": {"sources": [], "notes": []}, "token_count": 5})
        if path == "/api/chat/execute":
            return FakeResp(200, {"messages": [{"type": "human", "content": json["message"]},
                                               {"type": "ai", "content": "The midterm is in week 8."}]})
        return FakeResp(404)


URL = "http://localhost:5055"


def test_client_full_flow_and_password_header():
    api = FakeAPI(password="pw")
    nb = OpenNotebook(URL, "pw", session=api)
    assert nb.health()
    nid = nb.create_notebook("FIN 301")
    sid = nb.add_text_source(nid, "syllabus", "text")
    assert nb.ask(nid, [sid], "When is the midterm?") == "The midterm is in week 8."
    ctx = [c for c in api.calls if c[1] == "/api/chat/context"][0][2]
    assert ctx["context_config"]["sources"] == {"source:1": "full content"}


def test_wrong_password_and_offline_give_friendly_errors():
    for nb, word in ((OpenNotebook(URL, "bad", session=FakeAPI(password="pw")), "password"),
                     (OpenNotebook(URL, "", session=FakeAPI(down=True)), "running")):
        try:
            nb.create_notebook("x")
            assert False, "should fail"
        except NotebookError as exc:
            assert word in str(exc)
    assert not OpenNotebook(URL, "", session=FakeAPI(down=True)).health()


def test_page_explains_when_not_configured(app, sample_text):
    client = app.test_client()
    upload(client, sample_text)
    html = client.get("/classes/1/ask").get_data(as_text=True)
    assert "Not connected yet" in html
    assert "Not connected." in client.get("/settings").get_data(as_text=True)


def test_ask_page_uploads_syllabus_once_and_shows_answer(app, sample_text):
    api = FakeAPI()
    app.extensions["notebook"] = OpenNotebook(URL, "", session=api)
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/ask")
    for _ in range(2):
        html = client.post("/classes/1/ask", data={"csrf": token, "question": "When is the midterm?"}).get_data(as_text=True)
        assert "The midterm is in week 8." in html
    paths = [c[1] for c in api.calls]
    assert paths.count("/api/notebooks") == 1 and paths.count("/api/sources/json") == 1
    assert "Connected." in client.get("/settings").get_data(as_text=True)


def test_ask_page_shows_error_when_offline(app, sample_text):
    app.extensions["notebook"] = OpenNotebook(URL, "", session=FakeAPI(down=True))
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/ask")
    html = client.post("/classes/1/ask", data={"csrf": token, "question": "When is the midterm?"}).get_data(as_text=True)
    assert "Could not get an answer" in html and "Is it running" in html
    assert client.post("/classes/1/ask", data={"question": "hi there"}).status_code == 400


def test_notebook_ai_writes_quiz_questions_without_an_anthropic_key(app, sample_text):
    import json as _json
    from syllabus_bot.open_notebook import NotebookAI

    class QuizAPI(FakeAPI):
        def request(self, method, url, headers=None, timeout=None, json=None):
            if url.endswith("/api/chat/execute"):
                self.calls.append((method, "/api/chat/execute", json))
                qs = [{"prompt": f"Q{i}?", "choices": ["a", "b", "c", "d"], "answer_index": 1, "explanation": "x"} for i in range(3)]
                return FakeResp(200, {"messages": [{"type": "ai", "content": "```json\n" + _json.dumps(qs) + "\n```"}]})
            return super().request(method, url, headers=headers, timeout=timeout, json=json)

    api = QuizAPI()
    nb = OpenNotebook(URL, "", session=api)
    app.extensions["notebook"], app.extensions["ai"] = nb, NotebookAI(nb)
    client = app.test_client()
    upload(client, sample_text)
    token = csrf(client, "/classes/1/quiz")
    client.post("/classes/1/quiz/start", data={"csrf": token, "kind": "starter"})
    conn = __import__("sqlite3").connect(app.config["DB_PATH"])
    assert conn.execute("SELECT COUNT(*) FROM questions WHERE kind = 'mcq'").fetchone()[0] > 0


def test_notes_feed_quizzes_and_the_go_over_this_list(app, sample_text):
    from syllabus_bot import db, quiz
    client = app.test_client()
    upload(client, sample_text)
    conn = db.connect(app.config["DB_PATH"])
    topic = conn.execute("SELECT * FROM topics ORDER BY id LIMIT 1").fetchone()
    word = topic["name"].split()[0]
    notes = f"Lecture 3\n\n{word} is explained here at length with a worked example for the exam, with plenty of detail."
    token = csrf(client, "/classes/1")
    resp = client.post("/classes/1/documents", data={"csrf": token, "kind": "notes", "text": notes}, follow_redirects=True)
    assert "New quizzes will draw on this material" in resp.get_data(as_text=True)
    parts = quiz.find_excerpts(conn, 1, topic)
    assert parts and "worked example" in parts[0][1]
