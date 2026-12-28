from datetime import date

from conftest import add_answers, utc
from syllabus_bot import db, planner, reminders

CFG = {"DEFAULT_TIMEZONE": "America/New_York", "SMTP_HOST": "", "SMTP_FROM": ""}


class RecordingEmail:
    configured = True

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, to, subject, body):
        if self.fail:
            raise RuntimeError("smtp down password=secret123")
        self.sent.append((to, subject, body))


class RecordingSms(RecordingEmail):
    def send(self, to, body):
        self.sent.append((to, body))


def settings(conn, **extra):
    db.set_settings(conn, {"email": "student@example.edu", "timezone": "America/New_York", **extra})
    return db.get_settings(conn, "America/New_York")


def test_no_channels_no_reminders(seeded):
    s = db.get_settings(seeded, "America/New_York")
    assert reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1)) == 0


def test_generates_due_and_nudge_and_dedupes(seeded):
    s = settings(seeded)
    first = reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    assert first > 0
    assert reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1)) == 0
    kinds = {r["kind"] for r in seeded.execute("SELECT kind FROM reminders")}
    assert {"due", "nudge"} <= kinds
    # exam: 7, 3, 1 day due reminders; homework: 3, 1 (only those still in the future)
    keys = {r["dedupe_key"] for r in seeded.execute("SELECT dedupe_key FROM reminders WHERE kind = 'due'")}
    assert "due:1:7:email" in keys and "due:1:1:email" in keys and "due:2:3:email" in keys


def test_past_times_are_not_scheduled(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 19, 20))
    sends = [r["send_at"] for r in seeded.execute("SELECT send_at FROM reminders")]
    assert all(t > "2026-10-19T20:00:00Z" for t in sends)


def test_sms_needs_consent(seeded):
    s = settings(seeded, phone="+15551230123", sms_opt_in="0")
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    assert not seeded.execute("SELECT 1 FROM reminders WHERE channel = 'sms'").fetchone()
    s = settings(seeded, sms_opt_in="1")
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    assert seeded.execute("SELECT 1 FROM reminders WHERE channel = 'sms'").fetchone()


def test_quiet_hours_wrap_midnight():
    s = {"timezone": "America/New_York", "quiet_start": "22", "quiet_end": "8"}
    assert reminders.in_quiet_hours(s, utc(2026, 10, 1, 3))      # 11 PM ET
    assert reminders.in_quiet_hours(s, utc(2026, 10, 1, 10))     # 6 AM ET
    assert not reminders.in_quiet_hours(s, utc(2026, 10, 1, 15))  # 11 AM ET
    assert not reminders.in_quiet_hours({**s, "quiet_start": "8", "quiet_end": "8"}, utc(2026, 10, 1, 10))


def test_delivery_sends_and_nudge_uses_fresh_numbers(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    add_answers(seeded, 1, [1.0], when="2026-10-12T12:00:00Z")
    email = RecordingEmail()
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 13, 23, 30), email_sender=email, sms_sender=RecordingSms())
    assert counts["sent"] >= 1 and counts["failed"] == 0
    nudge = [m for m in email.sent if "away from fully ready" in m[1]]
    assert nudge, email.sent
    assert "33% ready" in nudge[0][2] or "readiness is 33%" in nudge[0][2]
    assert "Reply" not in nudge[0][2]          # no text footer in email
    assert nudge[0][2].rstrip().endswith("Reminders page.")


def test_quiet_hours_defer_instead_of_send(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    email = RecordingEmail()
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 14, 4), email_sender=email, sms_sender=RecordingSms())
    assert email.sent == [] and counts["deferred"] > 0
    assert seeded.execute("SELECT COUNT(*) c FROM reminders WHERE status = 'pending'").fetchone()["c"] > 0


def test_unconfigured_email_goes_to_outbox(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 13, 23, 0))
    assert counts["outbox"] >= 1 and counts["sent"] == 0
    row = seeded.execute("SELECT * FROM reminders WHERE status = 'outbox'").fetchone()
    assert row["subject"] and row["body"]


def test_failure_is_recorded_without_secrets(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 13, 23, 0), email_sender=RecordingEmail(fail=True))
    assert counts["failed"] >= 1
    err = seeded.execute("SELECT error FROM reminders WHERE status = 'failed'").fetchone()["error"]
    assert "secret123" not in err


def test_stale_reminders_are_skipped(seeded):
    s = settings(seeded)
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 19, 15), email_sender=RecordingEmail())
    assert counts["skipped"] > 0


def test_sms_text_is_short_and_has_opt_out(seeded):
    s = settings(seeded, phone="+15551230123", sms_opt_in="1")
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    sms = RecordingSms()
    sms.configured = True
    reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 13, 23, 0), email_sender=RecordingEmail(), sms_sender=sms)
    assert sms.sent and all(len(b) <= 330 and b.endswith("Reply STOP to opt out.") for _, b in sms.sent)


def test_session_reminder_skipped_after_replan(seeded):
    s = settings(seeded)
    sessions = planner.build_plan(seeded, 1, today=date(2026, 10, 1))
    planner.save_plan(seeded, 1, sessions, today=date(2026, 10, 1))
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    planner.save_plan(seeded, 1, sessions, today=date(2026, 10, 1))   # rebuild: old session ids vanish
    counts = reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 9, 14), email_sender=RecordingEmail())
    assert counts["skipped"] > 0


def test_session_reminder_mentions_projected_gain(seeded):
    s = settings(seeded)
    seeded.execute("INSERT INTO study_sessions(id, class_id, topic_id, event_id, day, minutes, kind, title) "
                   "VALUES(10, 1, 2, 1, '2026-10-14', 45, 'study', 'Study: Bond pricing')")
    seeded.commit()
    reminders.generate_reminders(seeded, s, now=utc(2026, 10, 1))
    email = RecordingEmail()
    reminders.deliver_due(seeded, CFG, now=utc(2026, 10, 14, 13), email_sender=email)
    msgs = [m for m in email.sent if "Study session today" in m[1]]
    assert msgs and "from 0% to about 8%" in msgs[0][2]
