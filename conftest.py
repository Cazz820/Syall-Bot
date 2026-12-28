import json
import os
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from syllabus_bot import create_app, db  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


class FakeAI:
    """Deterministic stand-in for the Anthropic API."""

    available = True

    def __init__(self):
        self.calls = []

    def complete_json(self, system, user, max_tokens=4096):
        self.calls.append((system, user))
        if "Write" in user and "multiple-choice questions" in user:
            return [
                {"prompt": f"Question {i} about the topic?", "choices": ["A", "B", "C", "D"], "answer_index": i % 4,
                 "explanation": "Because."} for i in range(3)
            ]
        if "Grade the submission" in user:
            return {
                "criteria": [{"criterion": "Correct setup", "points_awarded": 18, "comment": "Good setup."},
                             {"criterion": "Calculation accuracy", "points_awarded": 99, "comment": "Check periods."}],
                "overall_comment": "Solid start. Show the discount rate.",
                "next_steps": ["Fix the period count"],
            }
        if "student's practice tool" in system or "describe how they grade" in system:
            return {"tone": "direct and encouraging", "strictness": 4, "detail_level": "detailed",
                    "feedback_format": "Scores then comments", "rewards": ["showing work"],
                    "common_deductions": ["missing steps"], "favorite_phrases": [],
                    "rubric": [{"criterion": "Correct setup", "points": 20, "description": ""},
                               {"criterion": "Calculation accuracy", "points": 20, "description": ""}]}
        raise AssertionError("unexpected AI call")


@pytest.fixture
def sample_text():
    with open(os.path.join(HERE, "sample_syllabus.txt"), encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture
def make_app(tmp_path):
    def factory(**extra):
        cfg = {"DATA_DIR": str(tmp_path / "data"), "DB_PATH": str(tmp_path / "data" / "test.db"), "TESTING": True,
               "SCHEDULER_ENABLED": False, "SECRET_KEY": "test", "DEFAULT_TIMEZONE": "America/New_York"}
        cfg.update(extra)
        return create_app(cfg)
    return factory


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(str(tmp_path / "unit.db"))
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture
def seeded(conn):
    """A class with three topics and two dated events."""
    conn.execute("INSERT INTO classes(id, name, folder, created_at) VALUES(1, 'FIN 301', '', '2026-09-01T00:00:00Z')")
    for i, name in enumerate(["Time value of money", "Bond pricing", "Risk and return"]):
        conn.execute("INSERT INTO topics(id, class_id, name, position) VALUES(?, 1, ?, ?)", (i + 1, name, i))
    conn.execute("INSERT INTO events(id, class_id, title, kind, due_date) VALUES(1, 1, 'Midterm 1', 'exam', '2026-10-20')")
    conn.execute("INSERT INTO events(id, class_id, title, kind, due_date) VALUES(2, 1, 'Problem Set 3', 'homework', '2026-10-12')")
    conn.commit()
    return conn


def add_answers(conn, topic_id, scores, when="2026-10-01T12:00:00Z", class_id=1):
    cur = conn.execute("INSERT INTO quiz_attempts(class_id, kind, started_at, finished_at, score) VALUES(?, 'starter', ?, ?, 0)",
                       (class_id, when, when))
    attempt = cur.lastrowid
    for s in scores:
        q = conn.execute("INSERT INTO questions(class_id, topic_id, kind, prompt, choices, answer_index, created_at) "
                         "VALUES(?, ?, 'mcq', 'q', '[\"a\",\"b\",\"c\",\"d\"]', 0, ?)", (class_id, topic_id, when)).lastrowid
        conn.execute("INSERT INTO attempt_questions(attempt_id, question_id, position) VALUES(?, ?, 0)", (attempt, q))
        conn.execute("INSERT INTO answers(attempt_id, question_id, topic_id, chosen_index, score, answered_at) VALUES(?, ?, ?, 0, ?, ?)",
                     (attempt, q, topic_id, s, when))
    conn.commit()
    return attempt


def utc(y, m, d, h=12, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=db.UTC)
