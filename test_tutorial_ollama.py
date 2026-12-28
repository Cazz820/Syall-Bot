import pytest

from syllabus_bot import create_app
from syllabus_bot.ai import AIError, OllamaClient
from syllabus_bot.config import load_env_file


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, resp):
        self.resp, self.sent = resp, None

    def post(self, url, json=None, timeout=None):
        self.sent = (url, json)
        return self.resp


def test_ollama_json_and_options():
    s = FakeSession(FakeResp(body={"message": {"content": '```json\n{"a": 1}\n```'}}))
    client = OllamaClient("http://localhost:11434/", "llama3.1:8b", session=s)
    assert client.available and client.provider == "Ollama (llama3.1:8b)"
    assert client.complete_json("sys", "user") == {"a": 1}
    url, payload = s.sent
    assert url == "http://localhost:11434/api/chat" and payload["format"] == "json" and payload["stream"] is False


def test_ollama_missing_model_message():
    client = OllamaClient("", "nope", session=FakeSession(FakeResp(status=404)))
    with pytest.raises(AIError, match="ollama pull nope"):
        client.complete("s", "u")


def test_ollama_not_available_without_model():
    assert not OllamaClient("", "").available


def test_env_file_loader(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text('# comment\nFOO_TEST_KEY="abc"\nEMPTY_ONE=\nOLLAMA_TEST=x y\n')
    monkeypatch.delenv("FOO_TEST_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_TEST", raising=False)
    load_env_file(str(f))
    import os
    assert os.environ["FOO_TEST_KEY"] == "abc" and os.environ["OLLAMA_TEST"] == "x y"
    assert "EMPTY_ONE" not in os.environ
    monkeypatch.delenv("FOO_TEST_KEY"); monkeypatch.delenv("OLLAMA_TEST")


@pytest.fixture()
def client(tmp_path):
    app = create_app({"DATA_DIR": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"), "SCHEDULER_ENABLED": False,
                      "TESTING": True, "OLLAMA_MODEL": "llama3.1:8b", "ANTHROPIC_API_KEY": ""})
    return app, app.test_client()


def test_ollama_chosen_when_no_key(client):
    app, _ = client
    assert isinstance(app.extensions["ai"], OllamaClient)


def test_all_tutorial_steps_render_and_mention_ai_setup(client):
    _, c = client
    for step in range(1, 6):
        r = c.get(f"/welcome?step={step}")
        assert r.status_code == 200
    page = c.get("/welcome?step=4").get_data(as_text=True)
    assert "ANTHROPIC_API_KEY" in page and "OLLAMA_MODEL" in page and "ollama pull" in page
    assert "Ollama (llama3.1:8b)" in page


def test_first_visit_redirects_then_skip_remembers(tmp_path):
    app = create_app({"DATA_DIR": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"), "SCHEDULER_ENABLED": False, "TESTING": True})
    app.config["TESTING"] = False  # the redirect is skipped in tests; switch it on for this check
    c = app.test_client()
    r = c.get("/", base_url="http://127.0.0.1:5000")
    assert r.status_code == 302 and "/welcome" in r.headers["Location"]
    page = c.get("/welcome", base_url="http://127.0.0.1:5000").get_data(as_text=True)
    token = page.split('name="csrf" value="')[1].split('"')[0]
    c.post("/welcome/done", data={"csrf": token}, base_url="http://127.0.0.1:5000")
    assert c.get("/", base_url="http://127.0.0.1:5000").status_code == 200


def test_connection_test_reports_missing_ai(tmp_path):
    app = create_app({"DATA_DIR": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"), "SCHEDULER_ENABLED": False, "TESTING": True})
    c = app.test_client()
    page = c.get("/welcome?step=4").get_data(as_text=True)
    token = page.split('name="csrf" value="')[1].split('"')[0]
    r = c.post("/welcome/test-ai", data={"csrf": token}, follow_redirects=True)
    assert "No AI is connected yet" in r.get_data(as_text=True)
