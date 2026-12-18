# Deadline Bot

Discord bot for the Le Cyber Sec group: Moodle deadline reminders, exam
timetable, plus extras (football, CTF, NAS status, quotes).

## Run and test
- Install: `pip install -r requirements.txt` (Python 3.12). This project uses
  `requirements.txt`, not `uv add`.
- Tests: `python -m unittest discover -s tests -v` (this is what CI runs).
- Quick syntax check: `python -m py_compile bot.py deadlines.py`.
- Config lives in `.env` (copy `.env.example`). Never commit it or any token.

## Layout
- `deadlines.py`: pure logic, no Discord code (Moodle parsing, `Store`,
  reminder rules, date parsing). Put new logic here so it can be unit tested.
- `bot.py`: Discord side (slash commands, the 15-minute `run_check` loop, posting).
- `football.py`, `standings.py`, `ctf.py`, `hangout.py`, `sysmon.py`,
  `helpmenu.py`, `banner.py`: feature modules wired up in `DeadlineBot.setup_hook`.
- `exams.json`: exam timetable. `data.json` (git-ignored): saved state.

## Rules to keep
- **Irish time only.** `TZ` is fixed to `Europe/Dublin`; there is no timezone
  setting. Show absolute times with `irish_time()`, not Discord `<t:..:F>` tags
  (those render in each viewer's own timezone). `<t:..:R>` (relative) is fine.
- **Mark a reminder as sent only after it is delivered** (`deliver()` in
  `bot.py`, `Store.mark_sent`). Marking first loses reminders when a post fails.
- Reminders post at `REMINDER_TIME` (default 09:00), not at the deadline's own time.
- Markers in `data["sent"]` are `key|<iso date>|...`; `prune()` parses the
  second part, so any new key must keep a date or datetime there.
- Add a regression test in `tests/` with every bug fix.

## Workflow
- Work on a branch and open a PR; don't push to `main`.
- **Merging to `main` deploys to the TrueNAS and restarts the live bot**
  (`.github/workflows/deploy.yml`). PRs only run checks.
- Known failing test: `test_standings.test_commands_and_highlights`
  (`KeyError: 'embed'`), failing on `main` too.
