from datetime import date

from syllabus_bot.extractor import extract_syllabus, extract_with_rules, find_dates, normalize


def test_course_basics(sample_text):
    r = extract_with_rules(sample_text, today=date(2026, 8, 1))
    assert r["course_name"].startswith("FIN 301")
    assert r["professor"] == "Prof. Dana Whitfield"
    assert r["term"] == "Fall 2026"
    assert "decide which projects" in r["summary"]
    assert len(r["outcomes"]) == 3


def test_events_have_kinds_and_dates(sample_text):
    r = extract_with_rules(sample_text, today=date(2026, 8, 1))
    by_title = {e["title"]: e for e in r["events"]}
    assert by_title["Problem Set 3"]["kind"] == "homework"
    assert by_title["Problem Set 3"]["due_date"] == "2026-10-12"
    assert by_title["Midterm Exam 1"]["kind"] == "exam"
    assert by_title["Midterm Exam 1"]["due_date"] == "2026-10-20"
    assert by_title["Valuation Lab"]["kind"] == "project"
    assert by_title["Final Exam"]["due_date"] == "2026-12-15"
    quiz = [e for e in r["events"] if e["kind"] == "quiz"]
    assert quiz and quiz[0]["due_date"] == "2026-09-29"
    dates = [e["due_date"] for e in r["events"]]
    assert dates == sorted(dates)


def test_review_sessions_and_days_off_are_not_deadlines():
    text = "Fall 2026\nWeek 5 (Oct 6): Midterm review\nWeek 6 (Oct 13): No class - fall break\nMidterm exam Oct 20\n"
    r = extract_with_rules(text, today=date(2026, 8, 1))
    assert [e["title"] for e in r["events"]] == ["Midterm exam"]


def test_week_prefix_is_removed_from_event_titles():
    r = extract_with_rules("Fall 2026\nWeek 7 (Oct 20): Midterm exam\n", today=date(2026, 8, 1))
    assert [e["title"] for e in r["events"]] == ["Midterm exam"]


def test_weekly_schedule_lines_are_not_events(sample_text):
    r = extract_with_rules(sample_text, today=date(2026, 8, 1))
    assert not any("Time value" in e["title"] for e in r["events"])


def test_materials(sample_text):
    r = extract_with_rules(sample_text, today=date(2026, 8, 1))
    names = [m["name"] for m in r["materials"]]
    assert any("Fundamentals of Corporate Finance" in n for n in names)
    assert any("calculator" in n.lower() for n in names)
    kinds = {m["name"]: m["kind"] for m in r["materials"]}
    assert any(k == "book" for k in kinds.values())


def test_topics_skip_non_topics(sample_text):
    r = extract_with_rules(sample_text, today=date(2026, 8, 1))
    names = [t["name"] for t in r["topics"]]
    assert names[:3] == ["Time value of money", "Bond pricing", "Risk and return"]
    assert "Capital budgeting" in names and "Cost of capital" in names
    assert not any("review" in n.lower() or "no class" in n.lower() for n in names)


def test_find_dates_formats():
    assert [d for _, _, d in find_dates("due 2026-10-20", 2026)] == [date(2026, 10, 20)]
    assert [d for _, _, d in find_dates("Oct. 20th, 2026", 2025)] == [date(2026, 10, 20)]
    assert [d for _, _, d in find_dates("9/29", 2026)] == [date(2026, 9, 29)]
    assert [d for _, _, d in find_dates("Feb 30", 2026)] == []  # not a real date
    assert find_dates("March 2027 will be fun", 2026) == []


def test_fall_term_rolls_january_into_next_year():
    assert [d for _, _, d in find_dates("Jan 12", 2026, fall_term=True)] == [date(2027, 1, 12)]


def test_empty_text_does_not_crash():
    r = extract_syllabus("", None)
    assert r["events"] == [] and r["topics"] == []


def test_normalize_cleans_ai_output():
    r = normalize({"course_name": "X", "events": [{"title": "Bad", "kind": "nonsense", "due_date": "not a date"},
                                                  {"title": "Ok", "kind": "weird", "due_date": "2026-10-20"}],
                   "topics": ["A", {"name": "B", "summary": "s"}, {"name": ""}], "materials": [{"name": "Book"}, "Pen"]},
                  method="ai")
    assert [e["title"] for e in r["events"]] == ["Ok"] and r["events"][0]["kind"] == "other"
    assert [t["name"] for t in r["topics"]] == ["A", "B"]
    assert [m["name"] for m in r["materials"]] == ["Book", "Pen"]
