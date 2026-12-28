"""Sylla-bot: turn a class syllabus into a personal study coach."""
import logging
import os
import secrets

from flask import Flask

from . import db
from .ai import AIClient, NoAI, OllamaClient
from .config import load_config

__version__ = "0.1.0"


def create_app(overrides=None):
    cfg = load_config(overrides)
    app = Flask(__name__)
    app.config.update(cfg)

    os.makedirs(cfg["DATA_DIR"], exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(cfg["DB_PATH"])), exist_ok=True)
    if not app.config["SECRET_KEY"]:
        # Stable across restarts without asking the student to configure anything.
        key_path = os.path.join(cfg["DATA_DIR"], ".secret_key")
        if os.path.exists(key_path):
            with open(key_path) as fh:
                app.config["SECRET_KEY"] = fh.read().strip()
        else:
            app.config["SECRET_KEY"] = secrets.token_hex(32)
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(app.config["SECRET_KEY"])

    conn = db.connect(cfg["DB_PATH"])
    db.init_db(conn)
    conn.close()

    # Order of preference: Claude (API key), then Ollama (local), then Open Notebook, then no AI.
    if cfg["ANTHROPIC_API_KEY"]:
        ai = AIClient(cfg["ANTHROPIC_API_KEY"], cfg["ANTHROPIC_MODEL"])
    elif cfg["OLLAMA_MODEL"]:
        ai = OllamaClient(cfg["OLLAMA_URL"], cfg["OLLAMA_MODEL"])
    else:
        ai = NoAI()
    app.extensions["ai"] = ai
    from .open_notebook import OpenNotebook

    notebook = OpenNotebook(cfg["OPEN_NOTEBOOK_URL"], cfg["OPEN_NOTEBOOK_PASSWORD"])
    app.extensions["notebook"] = notebook
    if not ai.available and notebook.configured:
        from .open_notebook import NotebookAI

        app.extensions["ai"] = NotebookAI(notebook)   # no key needed: Open Notebook supplies the AI

    from .security import init_security
    from .web import bp

    init_security(app)
    app.register_blueprint(bp)

    if cfg["SCHEDULER_ENABLED"] and not cfg["TESTING"]:
        # Flask's reloader starts the app twice; only run the scheduler in the real process.
        if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
            from .reminders import Scheduler

            scheduler = Scheduler(cfg)
            scheduler.start()
            app.extensions["scheduler"] = scheduler
    logging.getLogger("syllabus_bot").setLevel(logging.INFO)
    return app
