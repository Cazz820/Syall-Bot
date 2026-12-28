"""SQLite storage: schema, connection helpers, settings and time helpers."""
import json
import sqlite3
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

UTC = timezone.utc
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS classes (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    professor TEXT NOT NULL DEFAULT '',
    term TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    outcomes TEXT NOT NULL DEFAULT '[]',
    goal_grade REAL,               -- target final grade as a percentage, NULL = not set
    folder TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,            -- syllabus | rubric | professor_writing | reviews | submission
    filename TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS grade_categories (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    weight REAL NOT NULL,          -- percent of the final grade
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,            -- exam | quiz | homework | project | other
    due_date TEXT NOT NULL,        -- YYYY-MM-DD
    notes TEXT NOT NULL DEFAULT '',
    topic_ids TEXT,                -- JSON list, NULL means "all topics"
    category_id INTEGER REFERENCES grade_categories(id) ON DELETE SET NULL,
    score REAL                     -- the student's grade on this item, 0..100, NULL = not graded yet
);

CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other'
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 1.0,
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'mcq',   -- mcq | self
    prompt TEXT NOT NULL,
    choices TEXT NOT NULL,              -- JSON list
    answer_index INTEGER,               -- NULL for self-rating questions
    explanation TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'ai',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quiz_attempts (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'starter',   -- starter | practice
    started_at TEXT NOT NULL,
    finished_at TEXT,
    score REAL
);

CREATE TABLE IF NOT EXISTS attempt_questions (
    attempt_id INTEGER NOT NULL REFERENCES quiz_attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY,
    attempt_id INTEGER NOT NULL REFERENCES quiz_attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    chosen_index INTEGER NOT NULL,      -- -1 means "not sure yet"
    score REAL NOT NULL,                -- 0..1
    answered_at TEXT NOT NULL,
    UNIQUE (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS study_sessions (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    topic_id INTEGER REFERENCES topics(id) ON DELETE SET NULL,
    event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
    day TEXT NOT NULL,                  -- YYYY-MM-DD
    minutes INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'study', -- study | review | work
    title TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY,
    class_id INTEGER REFERENCES classes(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                 -- due | session | nudge
    channel TEXT NOT NULL,              -- email | sms
    send_at TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | outbox | failed | skipped
    sent_at TEXT,
    error TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS professor_profiles (
    class_id INTEGER PRIMARY KEY REFERENCES classes(id) ON DELETE CASCADE,
    profile TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'rules',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    title TEXT NOT NULL DEFAULT '',
    score REAL,
    max_score REAL,
    rubric TEXT NOT NULL DEFAULT '[]',
    comments TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT 'ai',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_class ON events(class_id, due_date);
CREATE INDEX IF NOT EXISTS idx_answers_attempt ON answers(attempt_id);
CREATE INDEX IF NOT EXISTS idx_sessions_day ON study_sessions(class_id, day);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, send_at);
"""

DEFAULT_SETTINGS = {
    "email": "",
    "phone": "",
    "sms_opt_in": "0",
    "remind_due": "1",
    "remind_sessions": "1",
    "remind_nudges": "1",
    "quiet_start": "22",      # hour, 24h clock
    "quiet_end": "8",
    "minutes_per_day": "45",
    "study_days": "0,1,2,3,4,5,6",   # Monday=0 ... Sunday=6
    "timezone": "",
    "theme": "plum",          # one of THEMES in web.py
    "display_name": "",
    "session_minutes": "45",  # length of one study block
    "tutorial_done": "0",     # 1 once the first-run walkthrough was finished or skipped
}


def utcnow():
    return datetime.now(UTC)


def to_ts(dt):
    return dt.astimezone(UTC).strftime(TS_FORMAT)


def from_ts(s):
    return datetime.strptime(s, TS_FORMAT).replace(tzinfo=UTC)


def get_tz(name):
    if ZoneInfo is not None and name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return UTC


def connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _add_column(conn, table, column, ddl):
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def init_db(conn):
    conn.executescript(SCHEMA)
    # databases made before the grade calculator existed get the new columns here
    _add_column(conn, "classes", "goal_grade", "REAL")
    _add_column(conn, "events", "category_id", "INTEGER REFERENCES grade_categories(id) ON DELETE SET NULL")
    _add_column(conn, "events", "score", "REAL")
    conn.commit()


def get_settings(conn, default_tz=""):
    values = dict(DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value FROM settings"):
        values[row["key"]] = row["value"]
    if not values.get("timezone"):
        values["timezone"] = default_tz or "UTC"
    return values


def set_settings(conn, updates):
    for key, value in updates.items():
        if key not in DEFAULT_SETTINGS:
            continue
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
    conn.commit()


def jloads(text, default=None):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
