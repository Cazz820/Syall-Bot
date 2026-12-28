"""Reminders: decide what to send, render it fresh, and deliver by email, text, or the in-app outbox."""
import json
import logging
import smtplib
import threading
from datetime import date, datetime, timedelta
from email.message import EmailMessage

import requests

from .db import UTC, connect, from_ts, get_settings, get_tz, jloads, to_ts, utcnow
from .progress import exam_topic_ids, readiness, topic_mastery

log = logging.getLogger("syllabus_bot.reminders")

DUE_OFFSETS = {"exam": (7, 3, 1), "quiz": (3, 1), "homework": (3, 1), "project": (3, 1), "other": (1,)}
NUDGE_OFFSETS = (7, 3)
STALE_AFTER = timedelta(hours=24)
SMS_FOOTER = " Reply STOP to opt out."
EMAIL_FOOTER = "\n\n\u2014 Sylla-bot. Change what you receive on the Reminders page."


# ------------------------------------------------------------ senders

class EmailSender:
    def __init__(self, cfg):
        self.cfg = cfg

    @property
    def configured(self):
        return bool(self.cfg.get("SMTP_HOST") and self.cfg.get("SMTP_FROM"))

    def send(self, to, subject, body):
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.cfg["SMTP_FROM"], to, subject
        msg.set_content(body)
        with smtplib.SMTP(self.cfg["SMTP_HOST"], self.cfg["SMTP_PORT"], timeout=30) as smtp:
            smtp.starttls()
            if self.cfg.get("SMTP_USER"):
                smtp.login(self.cfg["SMTP_USER"], self.cfg["SMTP_PASSWORD"])
            smtp.send_message(msg)


class SmsSender:
    def __init__(self, cfg, session=None):
        self.cfg = cfg
        self.session = session or requests

    @property
    def configured(self):
        return bool(self.cfg.get("TWILIO_ACCOUNT_SID") and self.cfg.get("TWILIO_AUTH_TOKEN") and self.cfg.get("TWILIO_FROM"))

    def send(self, to, body):
        sid = self.cfg["TWILIO_ACCOUNT_SID"]
        resp = self.session.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            data={"To": to, "From": self.cfg["TWILIO_FROM"], "Body": body},
            auth=(sid, self.cfg["TWILIO_AUTH_TOKEN"]),
            timeout=30,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"Text service returned {resp.status_code}")


# ------------------------------------------------------------ timing

def local_time(settings, day, hour):
    """UTC time for `hour`:00 on `day` in the student's time zone."""
    tz = get_tz(settings["timezone"])
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=tz).astimezone(UTC)


def in_quiet_hours(settings, now):
    tz = get_tz(settings["timezone"])
    hour = now.astimezone(tz).hour
    start, end = int(settings["quiet_start"]), int(settings["quiet_end"])
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def active_channels(settings):
    channels = []
    if settings["email"]:
        channels.append("email")
    if settings["phone"] and settings["sms_opt_in"] == "1":
        channels.append("sms")
    return channels


# ------------------------------------------------------------ planning

def _add(conn, class_id, kind, channel, send_at, payload, key, now):
    if send_at <= now:
        return 0
    cur = conn.execute(
        "INSERT OR IGNORE INTO reminders(class_id, kind, channel, send_at, payload, dedupe_key) VALUES(?, ?, ?, ?, ?, ?)",
        (class_id, kind, channel, to_ts(send_at), json.dumps(payload), key),
    )
    return cur.rowcount


def generate_reminders(conn, settings, now=None, horizon_days=30):
    """Create reminder rows for the next `horizon_days`. Safe to run often: duplicates are ignored."""
    now = now or utcnow()
    channels = active_channels(settings)
    if not channels:
        return 0
    tz = get_tz(settings["timezone"])
    today = now.astimezone(tz).date()
    last = today + timedelta(days=horizon_days)
    created = 0

    for ev in conn.execute(
        "SELECT * FROM events WHERE due_date >= ? AND due_date <= ? ORDER BY due_date", (today.isoformat(), last.isoformat())
    ):
        due = date.fromisoformat(ev["due_date"])
        if settings["remind_due"] == "1":
            for off in DUE_OFFSETS.get(ev["kind"], (1,)):
                for ch in channels:
                    created += _add(conn, ev["class_id"], "due", ch, local_time(settings, due - timedelta(days=off), 9),
                                    {"event_id": ev["id"], "offset": off}, f"due:{ev['id']}:{off}:{ch}", now)
        if settings["remind_nudges"] == "1" and ev["kind"] == "exam":
            for off in NUDGE_OFFSETS:
                for ch in channels:
                    created += _add(conn, ev["class_id"], "nudge", ch, local_time(settings, due - timedelta(days=off), 18),
                                    {"event_id": ev["id"], "offset": off}, f"nudge:{ev['id']}:{off}:{ch}", now)

    if settings["remind_sessions"] == "1":
        for s in conn.execute(
            "SELECT * FROM study_sessions WHERE done = 0 AND day >= ? AND day <= ? ORDER BY day", (today.isoformat(), last.isoformat())
        ):
            for ch in channels:
                created += _add(conn, s["class_id"], "session", ch, local_time(settings, date.fromisoformat(s["day"]), 8),
                                {"session_id": s["id"]}, f"session:{s['id']}:{ch}", now)
    conn.commit()
    return created


# ------------------------------------------------------------ rendering

def estimate_gain(conn, class_id, topic_id, minutes, event):
    """Rough guess at readiness gained by one session: it is assumed to close 25% of the topic's gap per 45 minutes."""
    if topic_id is None or event is None:
        return 0.0
    ids = exam_topic_ids(conn, event)
    weights = {r["id"]: r["weight"] for r in conn.execute("SELECT id, weight FROM topics WHERE class_id = ?", (class_id,))}
    total = sum(weights.get(t, 0) for t in ids)
    if topic_id not in ids or total <= 0:
        return 0.0
    gap = 1 - (topic_mastery(conn, class_id).get(topic_id) or 0.0)
    return round(weights[topic_id] / total * gap * 100 * min(1.0, minutes / 45.0) * 0.25, 1)


def render(conn, reminder, now=None):
    """Return (subject, body) using current numbers, or None if the thing it was about no longer exists."""
    now = now or utcnow()
    payload = jloads(reminder["payload"], {})
    cls = conn.execute("SELECT name FROM classes WHERE id = ?", (reminder["class_id"],)).fetchone()
    if not cls:
        return None
    course = cls["name"]

    if reminder["kind"] in ("due", "nudge"):
        ev = conn.execute("SELECT * FROM events WHERE id = ?", (payload.get("event_id"),)).fetchone()
        if not ev:
            return None
        days = (date.fromisoformat(ev["due_date"]) - now.date()).days
        when = "today" if days <= 0 else "tomorrow" if days == 1 else f"in {days} days"
        nice = date.fromisoformat(ev["due_date"]).strftime("%a, %b %d").replace(" 0", " ")
        if reminder["kind"] == "due":
            return (f"{ev['title']} is {when}", f"{ev['title']} ({course}) is {'due ' if ev['kind'] != 'exam' else ''}{when} \u2014 {nice}.")
        ready = readiness(conn, ev["class_id"], ev, as_of=now)
        if ready is None:
            return None
        away = round(100 - ready)
        mastery = topic_mastery(conn, ev["class_id"], now)
        weakest = conn.execute(
            "SELECT id, name FROM topics WHERE class_id = ?", (ev["class_id"],)
        ).fetchall()
        weakest = [t for t in sorted(weakest, key=lambda t: (mastery.get(t["id"]) or 0.0))][:1]
        tip = f" Best next step: {weakest[0]['name']}." if weakest else ""
        return (f"{ev['title']} is {when}: you are {away}% away from fully ready",
                f"{ev['title']} ({course}) is {when}. Your readiness is {ready:.0f}%, so you are {away}% away from fully ready.{tip}")

    if reminder["kind"] == "session":
        s = conn.execute("SELECT * FROM study_sessions WHERE id = ?", (payload.get("session_id"),)).fetchone()
        if not s or s["done"]:
            return None
        ev = conn.execute("SELECT * FROM events WHERE id = ?", (s["event_id"],)).fetchone() if s["event_id"] else None
        text = f"Today ({course}): {s['minutes']} minutes \u2014 {s['title']}."
        gain = estimate_gain(conn, s["class_id"], s["topic_id"], s["minutes"], ev) if s["kind"] == "study" else 0
        if gain >= 1 and ev:
            ready = readiness(conn, s["class_id"], ev, as_of=now) or 0
            text += f" Finishing it could move your readiness for {ev['title']} from {ready:.0f}% to about {min(100, ready + gain):.0f}%."
        return (f"Study session today: {s['title']}", text)
    return None


# ------------------------------------------------------------ delivery

def deliver_due(conn, cfg, now=None, email_sender=None, sms_sender=None):
    """Send every reminder whose time has come. Returns counts by outcome."""
    now = now or utcnow()
    settings = get_settings(conn, cfg.get("DEFAULT_TIMEZONE", ""))
    email_sender = email_sender or EmailSender(cfg)
    sms_sender = sms_sender or SmsSender(cfg)
    counts = {"sent": 0, "outbox": 0, "skipped": 0, "failed": 0, "deferred": 0}

    if in_quiet_hours(settings, now):
        counts["deferred"] = conn.execute(
            "SELECT COUNT(*) c FROM reminders WHERE status = 'pending' AND send_at <= ?", (to_ts(now),)
        ).fetchone()["c"]
        return counts

    rows = conn.execute("SELECT * FROM reminders WHERE status = 'pending' AND send_at <= ? ORDER BY send_at", (to_ts(now),)).fetchall()
    for r in rows:
        if now - from_ts(r["send_at"]) > STALE_AFTER:
            _mark(conn, r["id"], "skipped", now, "Too old to send")
            counts["skipped"] += 1
            continue
        rendered = render(conn, r, now)
        if rendered is None:
            _mark(conn, r["id"], "skipped", now, "No longer needed")
            counts["skipped"] += 1
            continue
        subject, body = rendered
        conn.execute("UPDATE reminders SET subject = ?, body = ? WHERE id = ?", (subject, body, r["id"]))
        try:
            if r["channel"] == "email":
                if email_sender.configured:
                    email_sender.send(settings["email"], subject, body + EMAIL_FOOTER)
                    status = "sent"
                else:
                    status = "outbox"
            else:
                if sms_sender.configured and settings["sms_opt_in"] == "1" and settings["phone"]:
                    sms_sender.send(settings["phone"], (subject + ". " + body)[:300] + SMS_FOOTER)
                    status = "sent"
                else:
                    status = "outbox"
            _mark(conn, r["id"], status, now)
            counts[status] += 1
        except Exception as exc:  # network, login, or provider errors
            log.warning("Reminder %s failed: %s", r["id"], type(exc).__name__)
            _mark(conn, r["id"], "failed", now, f"{type(exc).__name__}: could not deliver")
            counts["failed"] += 1
    conn.commit()
    return counts


def _mark(conn, reminder_id, status, now, error=""):
    conn.execute("UPDATE reminders SET status = ?, sent_at = ?, error = ? WHERE id = ?", (status, to_ts(now), error, reminder_id))
    conn.commit()


# ------------------------------------------------------------ background loop

class Scheduler(threading.Thread):
    """Checks for due reminders every minute while the app is running."""

    def __init__(self, cfg):
        super().__init__(daemon=True, name="reminder-scheduler")
        self.cfg = cfg
        self._stop_event = threading.Event()

    def tick(self):
        conn = connect(self.cfg["DB_PATH"])
        try:
            settings = get_settings(conn, self.cfg.get("DEFAULT_TIMEZONE", ""))
            generate_reminders(conn, settings)
            deliver_due(conn, self.cfg)
        finally:
            conn.close()

    def run(self):
        while not self._stop_event.wait(self.cfg.get("SCHEDULER_POLL_SECONDS", 60)):
            try:
                self.tick()
            except Exception:  # keep the loop alive
                log.exception("Scheduler tick failed")

    def stop(self):
        self._stop_event.set()
