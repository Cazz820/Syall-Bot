"""Settings read from environment variables (see .env.example)."""
import os


def load_env_file(path=".env"):
    """Read KEY=value lines from a .env file so nobody has to set variables by hand (works on Windows too).
    Real environment variables win over the file. Quotes around values are removed."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value:
            os.environ.setdefault(key, value)


def load_config(overrides=None):
    if not (overrides or {}).get("TESTING"):
        load_env_file()
    data_dir = os.environ.get("SYLLABUS_BOT_DATA", "data")
    cfg = {
        "DATA_DIR": data_dir,
        "DB_PATH": os.environ.get("SYLLABUS_BOT_DB", os.path.join(data_dir, "syllabus_bot.db")),
        "SECRET_KEY": os.environ.get("SECRET_KEY", ""),
        "MAX_CONTENT_LENGTH": 15 * 1024 * 1024,
        # AI (optional: the app still runs with simpler rules if no key is set)
        "ANTHROPIC_API_KEY": os.environ.get("ANTHROPIC_API_KEY", ""),
        "ANTHROPIC_MODEL": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        # Ollama (optional: free AI that runs on your own computer)
        "OLLAMA_URL": os.environ.get("OLLAMA_URL", "http://localhost:11434").strip(),
        "OLLAMA_MODEL": os.environ.get("OLLAMA_MODEL", "").strip(),
        # Open Notebook (optional: a separate program that answers questions about your syllabi)
        "OPEN_NOTEBOOK_URL": os.environ.get("OPEN_NOTEBOOK_URL", "").strip(),
        "OPEN_NOTEBOOK_PASSWORD": os.environ.get("OPEN_NOTEBOOK_PASSWORD", ""),
        # Email (optional: without these, reminders go to the in-app outbox)
        "SMTP_HOST": os.environ.get("SMTP_HOST", ""),
        "SMTP_PORT": int(os.environ.get("SMTP_PORT", "587")),
        "SMTP_USER": os.environ.get("SMTP_USER", ""),
        "SMTP_PASSWORD": os.environ.get("SMTP_PASSWORD", ""),
        "SMTP_FROM": os.environ.get("SMTP_FROM", ""),
        # Text messages (optional)
        "TWILIO_ACCOUNT_SID": os.environ.get("TWILIO_ACCOUNT_SID", ""),
        "TWILIO_AUTH_TOKEN": os.environ.get("TWILIO_AUTH_TOKEN", ""),
        "TWILIO_FROM": os.environ.get("TWILIO_FROM", ""),
        # Scheduler
        "SCHEDULER_ENABLED": os.environ.get("SCHEDULER_ENABLED", "1") == "1",
        "SCHEDULER_POLL_SECONDS": int(os.environ.get("SCHEDULER_POLL_SECONDS", "60")),
        "DEFAULT_TIMEZONE": os.environ.get("DEFAULT_TIMEZONE", "America/New_York"),
        "ALLOWED_HOSTS": os.environ.get("ALLOWED_HOSTS", ""),  # extra host names allowed to reach the app (comma separated)
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_HTTPONLY": True,
        "TESTING": False,
    }
    if overrides:
        cfg.update(overrides)
    return cfg
