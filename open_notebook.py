"""Optional connection to Open Notebook (a separate program you run yourself).

Why it exists: Open Notebook can answer questions about documents using an AI model it manages.
Sylla-bot sends it each class's syllabus and then asks it questions on the student's behalf.
If Open Notebook is not running, nothing else in Sylla-bot changes.

NOTE: written from Open Notebook's public documentation and tested against a stand-in copy of its
API, not the real program. Every field name lives in one place below so it is easy to adjust after
checking http://localhost:5055/docs on your own machine.
"""
import requests

TIMEOUT = 20
ASK_TIMEOUT = 120


class NotebookError(Exception):
    """Something went wrong talking to Open Notebook; the message is safe to show the student."""


class OpenNotebook:
    def __init__(self, base_url="", password="", session=None):
        self.base = (base_url or "").rstrip("/")
        self.password = password or ""
        self.http = session or requests

    @property
    def configured(self):
        return bool(self.base)

    # -- plumbing ---------------------------------------------------------------
    def _headers(self):
        return {"Authorization": f"Bearer {self.password}"} if self.password else {}

    def _call(self, method, path, timeout=TIMEOUT, **kw):
        if not self.configured:
            raise NotebookError("Open Notebook is not set up. Add OPEN_NOTEBOOK_URL (see the README).")
        try:
            resp = self.http.request(method, self.base + path, headers=self._headers(), timeout=timeout, **kw)
        except requests.RequestException:
            raise NotebookError("Could not reach Open Notebook. Is it running?") from None
        if resp.status_code == 401:
            raise NotebookError("Open Notebook rejected the password. Check OPEN_NOTEBOOK_PASSWORD.")
        if resp.status_code >= 400:
            raise NotebookError(f"Open Notebook returned an error ({resp.status_code}). "
                                "Check that it has an AI model set up in its Settings.")
        try:
            return resp.json()
        except ValueError:
            raise NotebookError("Open Notebook sent a reply this app could not read.") from None

    # -- calls ------------------------------------------------------------------
    def health(self):
        """True if the service answers. /health is outside /api and needs no password."""
        if not self.configured:
            return False
        try:
            return self.http.get(self.base + "/health", timeout=5).status_code == 200
        except requests.RequestException:
            return False

    def create_notebook(self, name, description=""):
        data = self._call("POST", "/api/notebooks", json={"name": name, "description": description})
        return data["id"]

    def add_text_source(self, notebook_id, title, text):
        data = self._call("POST", "/api/sources/json", json={
            "type": "text", "title": title, "content": text, "notebook_id": notebook_id,
            "notebooks": [notebook_id], "embed": True, "async_processing": False})
        return data["id"]

    def ask(self, notebook_id, source_ids, question):
        """Ask a question about the given sources; returns the answer text."""
        session = self._call("POST", "/api/chat/sessions", json={"notebook_id": notebook_id, "title": "Sylla-bot"})
        context = self._call("POST", "/api/chat/context", json={
            "notebook_id": notebook_id,
            "context_config": {"sources": {sid: "full content" for sid in source_ids}, "notes": {}}})
        data = self._call("POST", "/api/chat/execute", timeout=ASK_TIMEOUT, json={
            "session_id": session["id"], "message": question, "context": context.get("context", context)})
        return _last_answer(data)


def _last_answer(data):
    """Pull the assistant's last message out of the reply, tolerating small shape differences."""
    messages = data.get("messages") if isinstance(data, dict) else None
    for msg in reversed(messages or []):
        if msg.get("type") in ("ai", "assistant") and msg.get("content"):
            return str(msg["content"]).strip()
    if isinstance(data, dict) and data.get("answer"):
        return str(data["answer"]).strip()
    raise NotebookError("Open Notebook did not return an answer. Check that it has a chat model set up.")


class NotebookAI:
    """Lets every AI feature (quizzes, syllabus reading, grading) run through Open Notebook,
    so people with no Anthropic key can still use them. Same two methods as ai.AIClient."""

    provider = "Open Notebook"

    def __init__(self, notebook):
        self.nb = notebook
        self._scratch = None

    @property
    def available(self):
        return self.nb.configured

    def complete_json(self, system, user, max_tokens=4096):
        from .ai import AIError, extract_json
        try:
            if not self._scratch:
                self._scratch = self.nb.create_notebook("Sylla-bot helper", "Scratch notebook used by Sylla-bot")
            message = f"{system}\nReply with JSON only, no other text.\n\n{user}"
            data = self.nb._call("POST", "/api/chat/sessions", json={"notebook_id": self._scratch, "title": "Sylla-bot task"})
            context = self.nb._call("POST", "/api/chat/context", json={"notebook_id": self._scratch,
                                    "context_config": {"sources": {}, "notes": {}}})
            reply = self.nb._call("POST", "/api/chat/execute", timeout=ASK_TIMEOUT, json={
                "session_id": data["id"], "message": message, "context": context.get("context", context)})
            return extract_json(_last_answer(reply))
        except NotebookError as exc:
            raise AIError(str(exc)) from exc
