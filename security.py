"""Browser-facing protections for a program that runs on your own computer.

- Security headers: block other sites from framing Sylla-bot, forbid inline scripts, and limit where the page may load things from.
- Host check: refuse requests whose Host header is not this computer. This stops "DNS rebinding", a trick where a
  malicious web page makes your browser talk to a local program as if it were that page's own server.
"""
from flask import abort, request

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


def _host_only(value):
    value = (value or "").strip().lower()
    if value.startswith("["):  # [::1]:5000
        return value.split("]")[0] + "]"
    return value.split(":")[0]


def init_security(app):
    extra = {h.strip().lower() for h in (app.config.get("ALLOWED_HOSTS") or "").split(",") if h.strip()}

    @app.before_request
    def check_host():
        if app.config.get("TESTING") or app.config.get("DISABLE_HOST_CHECK"):
            return None
        if _host_only(request.host) not in LOCAL_HOSTS | extra:
            abort(400, "Unexpected host name. Open Sylla-bot at http://127.0.0.1:5000 (or add your host name to ALLOWED_HOSTS).")

    @app.after_request
    def add_headers(resp):
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.endpoint != "static":
            resp.headers.setdefault("Cache-Control", "no-store")  # study data should not linger in browser caches
        return resp
