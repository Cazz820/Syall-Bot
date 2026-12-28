from datetime import date

import pytest

from conftest import add_answers, utc
from syllabus_bot import planner, progress


def test_mastery_recent_answers_count_more(seeded):
    add_answers(seeded, 1, [0.0], when="2026-09-01T12:00:00Z")   # old miss
    add_answers(seeded, 1, [1.0], when="2026-10-01T12:00:00Z")   # recent hit
    m = progress.topic_mastery(seeded, 1, as_of=utc(2026, 10, 1))[1]
    assert 0.8 < m < 1.0   # old answer is ~2 half-lives old
    assert progress.topic_mastery(seeded, 1, as_of=utc(2026, 9, 1))[1] == 0.0  # in the past, only the old miss exists


def test_untested_is_none_and_labelled(seeded):
    m = progress.topic_mastery(seeded, 1, as_of=utc(2026, 10, 1))
    assert m[2] is None
    assert progress.label_for(None) == "Untested"
    assert progress.label_for(0.85) == "Solid"
    assert progress.label_for(0.5) == "Brush up"
    assert progress.label_for(0.49) == "Gap"


def test_readiness_is_weighted_and_counts_untested_as_zero(seeded):
    add_answers(seeded, 1, [1.0])
    add_answers(seeded, 2, [1.0])
    exam = seeded.execute("SELECT * FROM events WHERE id = 1").fetchone()
    assert progress.readiness(seeded, 1, exam, as_of=utc(2026, 10, 1)) == pytest.approx(66.7, abs=0.1)
    seeded.execute("UPDATE topics SET weight = 2 WHERE id = 3")   # untested topic now counts double
    seeded.commit()
    assert progress.readiness(seeded, 1, exam, as_of=utc(2026, 10, 1)) == pytest.approx(50.0, abs=0.1)


def test_readiness_respects_event_topic_list(seeded):
    add_answers(seeded, 1, [1.0])
    seeded.execute("UPDATE events SET topic_ids = '[1]' WHERE id = 1")
    seeded.commit()
    exam = seeded.execute("SELECT * FROM events WHERE id = 1").fetchone()
    assert progress.readiness(seeded, 1, exam, as_of=utc(2026, 10, 1)) == 100.0


def test_history_compares_past_and_present(seeded):
    add_answers(seeded, 1, [0.0], when="2026-09-20T12:00:00Z")
    add_answers(seeded, 1, [1.0], when="2026-10-05T12:00:00Z")
    exam = seeded.execute("SELECT * FROM events WHERE id = 1").fetchone()
    hist = progress.readiness_history(seeded, 1, exam)
    assert len(hist) == 2
    assert hist[0]["readiness"] < hist[1]["readiness"]


def test_next_event(seeded):
    assert progress.next_event(seeded, 1, today=date(2026, 10, 1))["title"] == "Problem Set 3"
    assert progress.next_event(seeded, 1, today=date(2026, 10, 1), kind="exam")["title"] == "Midterm 1"
    assert progress.next_event(seeded, 1, today=date(2026, 11, 1)) is None


# ----------------------------------------------------------------- planner

def test_plan_stays_before_exam_and_within_daily_minutes(seeded):
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1), minutes_per_day=45)
    study = [s for s in sessions if s["kind"] in ("study", "review")]
    assert study
    assert all(s["day"] < "2026-10-20" for s in sessions if s["event_id"] == 1)
    per_day = {}
    for s in study:
        per_day[s["day"]] = per_day.get(s["day"], 0) + s["minutes"]
    assert max(per_day.values()) <= 45


def test_weak_topics_get_more_time(seeded):
    add_answers(seeded, 1, [1.0, 1.0], when="2026-10-01T10:00:00Z")      # topic 1 solid
    # topics 2 and 3 untested
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 2), minutes_per_day=60)
    minutes = {}
    for s in sessions:
        if s["kind"] == "study":
            minutes[s["topic_id"]] = minutes.get(s["topic_id"], 0) + s["minutes"]
    assert minutes.get(2, 0) > minutes.get(1, 0)
    assert minutes.get(3, 0) > minutes.get(1, 0)


def test_last_two_days_are_review(seeded):
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1), minutes_per_day=45)
    tail = {s["day"]: s["kind"] for s in sessions if s["event_id"] == 1 and s["day"] >= "2026-10-18"}
    assert set(tail.values()) == {"review"}


def test_homework_gets_work_block_the_day_before(seeded):
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1))
    work = [s for s in sessions if s["kind"] == "work"]
    assert len(work) == 1 and work[0]["day"] == "2026-10-11" and work[0]["minutes"] == 60


def test_respects_allowed_weekdays(seeded):
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1), allowed_weekdays={0, 2, 4})  # Mon, Wed, Fri
    for s in sessions:
        if s["kind"] == "study":
            assert date.fromisoformat(s["day"]).weekday() in {0, 2, 4}


def test_no_plan_when_exam_is_tomorrow_and_no_days(seeded):
    seeded.execute("UPDATE events SET due_date = '2026-10-02' WHERE id = 1")
    seeded.commit()
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 2))
    assert not [s for s in sessions if s["event_id"] == 1]


def test_save_plan_keeps_finished_sessions(seeded):
    seeded.execute("INSERT INTO study_sessions(class_id, topic_id, day, minutes, kind, title, done) VALUES(1, 1, '2026-10-02', 30, 'study', 'Done one', 1)")
    seeded.commit()
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1))
    planner.save_plan(seeded, 1, sessions, today=date(2026, 10, 1))
    assert seeded.execute("SELECT COUNT(*) c FROM study_sessions WHERE done = 1").fetchone()["c"] == 1
    planner.save_plan(seeded, 1, sessions, today=date(2026, 10, 1))   # rebuilding does not pile up duplicates
    assert seeded.execute("SELECT COUNT(*) c FROM study_sessions WHERE done = 0").fetchone()["c"] == len(sessions)
