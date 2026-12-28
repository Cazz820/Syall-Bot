# Sylla-bot

**What it does:** Sylla-bot reads your class syllabus, shows what is due and what you need to learn, tests what you already know, builds a study schedule, tracks how ready you are for your next exam, reminds you by email or text, and gives practice feedback in your professor's grading style.

## Quick start

Needs Python 3.10 or newer (tested on 3.13).

```bash
git clone https://github.com/YOUR-USERNAME/sylla-bot.git
cd sylla-bot
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py            # then open http://127.0.0.1:5000
```

GitHub stores the code. It does not run it: the app runs on your own computer (or a server you set up).

It runs with no setup. Add keys (below) to unlock the smarter and delivery features. Your files and database are stored in the `data/` folder on your own computer.

## What works with and without keys

| Feature | No keys | With `ANTHROPIC_API_KEY` |
| --- | --- | --- |
| Read a syllabus (PDF, Word, PowerPoint, Excel, OpenDocument, CSV, HTML, RTF, text) | Simple rules find dates, materials, topics | AI reads any layout and writes plain-English summaries |
| Quizzes | Self-rating ("how well could you explain this?") | Written multiple-choice questions per topic |
| Gap report, progress bar, study plan | Works | Works (more accurate with real quizzes) |
| Professor mode | Learns the rubric from your files; shows it as a checklist | Learns tone and style; grades practice work with rubric scores |
| Reminders | Saved to the in-app outbox | Same, plus email (SMTP) and text (Twilio) when configured |

## How it works, in plain English

- **Class folders:** each uploaded syllabus creates a class with its own folder under `data/classes/`.
- **Breakdown:** dates (exams, homework, projects, quizzes), materials, topics and learning goals. You can fix anything it got wrong.
- **Mastery and readiness:** each quiz answer counts toward its topic, newer answers count more (an answer loses half its weight every 14 days). Readiness for an exam is the weighted average over its topics. Topics you have not been tested on count as zero.
- **Study plan:** sessions are placed backward from each exam date. Bigger gaps get more minutes, the last two days are review, and homework or projects get a work block the day before they are due.
- **Reminders:** a background loop checks every minute while the app is running. Due dates, study sessions, and "you are X% away from ready" nudges. Quiet hours are respected, and stale reminders are skipped instead of sent late.
- **Professor mode:** uses only files you upload plus review text you paste yourself. It does not scrape review websites. Feedback is labeled as a practice estimate.

## Grade goal

Open a class and choose the **Grades** tab. Pick a goal (a letter or a number), enter the scores you have, and Sylla-bot shows your current grade and the average you need on everything that is left, plus a needed score for each open item. Grading weights are read from the syllabus ("Midterm 30%") and can be corrected on that page. It does not know about curves, dropped scores or extra credit.

## Settings: colors, preferences and bug reports

Open **Settings** in the left menu.

- **Color scheme:** eight looks (Teal, Sage, Periwinkle, Forest, Ocean, Teal and orange, Rose, Plum). Plum is the default. Your choice is saved and applies to every screen.
- **Account and study preferences:** your name, how many minutes you can study per day, how long one study session is, and which days you can study. Rebuild a plan from the Study plan page to use new values.
- **Report a bug:** writes your note to `bug_reports.jsonl` in the data folder on your computer. Nothing is sent anywhere. To share a report, send that file or paste the text into a GitHub issue.
- **Reminders:** email and text options, quiet hours and time zone (see the next section).

The page fonts (Fascinate for the logo, Josefin Sans for headings and buttons, Space Grotesk for big numbers, Inter for text) load from Google Fonts. Without an internet connection the app still works and falls back to your computer's default fonts.

## Turning on email and text

Copy `.env.example` to `.env` and fill in the values you need. Sylla-bot reads `.env` by itself when it starts (on Windows, Mac and Linux). The first time you open it, a short tutorial explains how to connect Claude (an API key) or Ollama (free, local AI). You can replay it from Settings. If you prefer to set variables in your shell instead:

```bash
set -a; source .env; set +a
python run.py
```

- **Email:** any SMTP account (`SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`). For Gmail, use an app password.
- **Text:** a Twilio account and number. Texts only send if you check the consent box on the Reminders page, and every text ends with "Reply STOP to opt out."
- Reminders only go out while the app is running. To keep it running all the time, run it on an always-on computer or a small server.

## Optional: Open Notebook
Set `OPEN_NOTEBOOK_URL` in `.env` and Open Notebook supplies the AI: real written quizzes, an "Ask about this class" page, and better syllabus reading, with no Anthropic key. Steps are in `docs/ADDING-AI-LATER.md`.

**Finding your gaps:** add your notes, slides or readings on a class page ("Add another file", kind "Class notes, slides or readings"). Quizzes are then written from that material, and each quiz result lists passages to go over for your weak topics.

## Adding AI later

The app is complete without a key. See [docs/ADDING-AI-LATER.md](docs/ADDING-AI-LATER.md) for what a key adds and the order to switch it on.

## Safety and privacy

- Binds to `127.0.0.1` by default, so only your computer can open it. There are **no accounts or passwords yet**: do not expose it to the internet as it is (see "Next steps").
- Uploaded text is passed to the AI inside fenced blocks and treated as data, so instructions hidden in a file are ignored.
- Forms are protected with a per-session token; file names are sanitized; pages escape all uploaded text.
- If you use AI features, syllabus and practice-work text is sent to the Anthropic API. Check your school's policy on AI tools before uploading graded work.

## Project layout

```
run.py                     start the app
syllabus_bot/
  extractor.py             syllabus -> dates, materials, topics (AI or rules)
  quiz.py                  questions, attempts, scoring
  progress.py              mastery, readiness, history, gap report
  planner.py               study schedule
  reminders.py             what to send, quiet hours, email/text/outbox, scheduler
  professor.py             style profile and practice grading
  web.py, templates/       pages (static/style.css holds the 8 color schemes)
tests/                     93 tests (run: python -m pytest)
```

## Next steps (phase 5)

Accounts and login, hosting, per-user storage, a calendar export (.ics), and an import for question banks you already have.

## Security and privacy

Sylla-bot is built to run on your own computer for one person.

- **Your data stays local.** Classes, grades and uploaded files live in the `data/` folder. The only thing sent out is text to the AI service, and only if you add an `ANTHROPIC_API_KEY`. Without a key, nothing leaves your computer.
- **No login.** Anyone who can open the page can see everything, so keep the default `--host 127.0.0.1` (this computer only). The app warns you if you pick another address, and refuses `--debug` with one.
- **Never commit `.env` or `data/`.** They hold your keys, database and secret key. Both are already in `.gitignore`.
- **Built-in protections:** form tokens against forged requests, a check that the page is opened at this computer's address (blocks "DNS rebinding"), a strict Content-Security-Policy, blocks on framing by other sites, safe file names, limits on upload size, PDF pages and files that unpack huge ("zip bombs"), and fencing of uploaded text so it cannot give the AI instructions.
- **Reminders** go through your own email or Twilio account. Keep those passwords in `.env` only.
- **Found a problem?** Please open a private security advisory on the GitHub repository instead of a public issue.

If you host it for other people, add a login and HTTPS in front of it first. This version is not designed for that.
