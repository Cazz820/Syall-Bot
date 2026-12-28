# Plan: adding AI later

**Why this matters:** Sylla-bot works fully without AI today. This plan lists what a key would add, what it costs in effort, and the order to turn things on, so you can add it in small safe steps.

## What the app does today with no key
| Feature | No-key behavior |
| --- | --- |
| Read a syllabus | Simple rules find dates, materials and topics. Unusual layouts may be missed; fix anything on the class page. |
| Quizzes | Self-rating: you say how well you know each topic. |
| Gap report, readiness bar, study plan, grade goal, reminders (in-app) | Work the same. |
| Professor mode | Learns the grading rubric from your files and shows it as a checklist. No automatic grading. |

## What a key adds
| Feature | With a key |
| --- | --- |
| Read a syllabus | Handles any layout and writes plain-English summaries. |
| Quizzes | Written multiple-choice questions per topic with explanations. |
| Professor mode | Style learning plus rubric-based practice grading. |

## Order to turn things on
1. **Get a key** from the Anthropic Console and set a monthly spending limit there.
2. **Add it locally:** copy `.env.example` to `.env`, fill in `ANTHROPIC_API_KEY`, and start the app (see the README).
3. **Try syllabus reading first.** Upload one syllabus you already uploaded before and compare the results.
4. **Then quizzes.** Take one quiz and check that the questions match the topics.
5. **Last, professor mode.** Grade one old assignment and see whether the scores feel fair. Scores are practice estimates.

## Before sharing the app with other people
- **Add accounts first.** Without logins, everyone would share one set of data and one key.
- **Keep the key on the server only.** Never put it in the web page or in GitHub. `.env` is already excluded from Git.
- **Set limits.** Cap uploads per student per day so one person cannot use up the budget.
- **Tell students what is sent.** Syllabus and practice-work text goes to the Anthropic API. Check your school's policy on AI tools.

## Test checklist when you add it
- Run `python -m pytest` (the tests use a fake AI, so they never spend money).
- Try a bad syllabus (a photo-only PDF) and confirm you get a friendly error.
- Turn the key off again and confirm the app still works.

## Optional: Open Notebook ("Ask about this class")
**What it does:** with this connected, Sylla-bot has no need for an Anthropic key. Open Notebook writes the quiz questions, reads syllabi and grades practice work, and also answers plain-English questions about a class's syllabus. Open Notebook is a separate free program you run yourself, and Sylla-bot still works fully without it.

**Set it up**
1. Run Open Notebook (its own README has a Docker command). In its Settings, add an AI model: a provider key, or a free local one such as Ollama.
2. Copy `.env.example` to `.env` and set `OPEN_NOTEBOOK_URL=http://localhost:5055`. Add `OPEN_NOTEBOOK_PASSWORD` only if you set one in Open Notebook.
3. Restart Sylla-bot. Settings > Smart features shows "Connected", and each class gets an "Ask about this class" page.

**How it works:** the first question creates a notebook for the class and uploads its syllabus text once. Later questions reuse them.

**Honest status:** this was written from Open Notebook's public docs and tested only against a stand-in copy of its API. If a question fails on your machine, open `http://localhost:5055/docs` and compare the field names with the ones at the top of `syllabus_bot/open_notebook.py`; they are all in that one file.
