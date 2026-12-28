import io
import zipfile

import pytest

from syllabus_bot import create_app
from syllabus_bot.parsing import ParseError, extract_text


@pytest.fixture()
def strict_client(tmp_path):
    """A client with the host check switched on (the normal test client turns it off)."""
    app = create_app({"DATA_DIR": str(tmp_path), "DB_PATH": str(tmp_path / "t.db"), "SCHEDULER_ENABLED": False, "TESTING": False})
    app.config["TESTING"] = False
    from syllabus_bot import db
    conn = db.connect(str(tmp_path / "t.db"))
    db.set_settings(conn, {"tutorial_done": "1"})
    conn.close()
    return app.test_client()


def test_security_headers_present(strict_client):
    resp = strict_client.get("/", base_url="http://127.0.0.1:5000")
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["Referrer-Policy"] == "no-referrer"


def test_foreign_host_is_refused(strict_client):
    assert strict_client.get("/", base_url="http://evil.example:5000").status_code == 400
    assert strict_client.get("/", base_url="http://localhost:5000").status_code == 200


def test_post_without_token_is_refused(strict_client):
    resp = strict_client.post("/settings", data={"email": "a@b.co"}, base_url="http://127.0.0.1:5000")
    assert resp.status_code == 400


def test_no_inline_scripts_in_pages(strict_client):
    html = strict_client.get("/", base_url="http://127.0.0.1:5000").get_data(as_text=True)
    assert "onchange=" not in html and "onclick=" not in html and "<script>" not in html


def test_zip_bomb_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * (120 * 1024 * 1024))
    assert len(buf.getvalue()) < 1024 * 1024  # tiny on disk, huge once opened
    with pytest.raises(ParseError, match="unusually large"):
        extract_text("bomb.docx", buf.getvalue())


def test_markup_in_class_text_is_escaped(strict_client):
    base = "http://127.0.0.1:5000"
    page = strict_client.get("/", base_url=base).get_data(as_text=True)
    token = page.split('name="csrf" value="')[1].split('"')[0]
    resp = strict_client.post("/settings", data={"csrf": token, "display_name": "<script>alert(1)</script>"},
                              base_url=base, follow_redirects=True)
    body = resp.get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body
