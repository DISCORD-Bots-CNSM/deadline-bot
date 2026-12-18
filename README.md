# Le Cyber Sec Deadline Bot

Posts a reminder in Discord **7 days before** each Moodle deadline, tells you
when a due date moves, and lets anyone add deadlines that aren't on Moodle.

| Command | What it does |
|---|---|
| `/deadline list` | Upcoming deadlines (Moodle + added ones) |
| `/deadline today` and `/deadline week` | Private quick filters for your own outstanding deadlines |
| `/deadline add title date [time]` | Add one, e.g. `Lab report` `12/12/2026` `17:00` |
| `/deadline remove id` | Remove one you added (ID from `/deadline list`) |
| `/deadline alerts enable [days]` | Opt into personal deadline DMs, e.g. `7,1` |
| `/deadline digest enable` | Get a daily DM with your next 7 days |
| `/deadline export` | Download an `.ics` file for your upcoming deadlines |
| `/deadline refresh` | Check Moodle right now |
| `/premierleague` | Premier League standings with Manchester United in red |
| `/ekstraklasa` | Ekstraklasa standings with Motor Lublin in yellow |
| `/quote` | Submit your quote of the day |
| `/freedom` | Countdown to the end of exams |
| `/server` | NAS status: CPU, RAM, storage, uptime and (optionally) pool health |
| `/speedtest` | Download and upload speed of the NAS's internet connection (shared 10-minute cooldown after each attempt) |
| `/uptime` | How long the bot and the NAS have been up |
| `/serveralerts on/off` | Owner only: post NAS alerts (full disk, degraded pool, TrueNAS alerts) in this channel |

Moodle is checked every 3 hours. Reminders are posted once each; if the bot
was offline when a reminder was due, it posts it as soon as it's back. Reminder
posts include personal **Done**, **Snooze 1d**, and **Snooze 3d** buttons. These
only affect the person who clicked them. Personal DMs and the 08:00 daily digest
are opt-in; digest time uses the configured timezone. Each morning at 10:00,
the bot asks everyone to submit a quote with `/quote`; it randomly posts one
submission in the deadline channel at 13:00. Both times use the configured
timezone. The bot also posts a quick exam-reaction poll after each exam.

---

## 1. Create the bot account (Ernest, server owner)

1. Go to <https://discord.com/developers/applications> → **New Application** → name it (e.g. *Deadline Bot*).
2. **Bot** tab → **Reset Token** → copy it. This goes in `.env` as `DISCORD_TOKEN`.
   Treat it like a password. If it ever leaks, press Reset Token again.
3. **OAuth2 → URL Generator**: tick **bot** and **applications.commands**.
   Under bot permissions tick **View Channels**, **Send Messages**, **Embed Links**.
4. Open the generated URL and add the bot to **Le Cyber Sec**.
5. Make sure the bot's role can see and post in **#📅-deadlines**.

## 2. Get the Moodle link

Moodle → **Calendar** → **Import or export calendars** → **Export calendar**:
- Events to export: **All courses**
- Time period: **Recent and upcoming** (not *Custom*, which is a fixed range that won't roll forward)
- **Get calendar URL** → copy into `.env` as `MOODLE_ICAL_URL`.

The link is private (it contains a token). If it leaks, regenerate the token
from the same Moodle page; the old link stops working.

## 3. Run it (friend hosting)

### Option A: Docker (recommended)

```bash
cd deadline-bot
cp .env.example .env     # then fill in the 3 values
docker compose up -d --build
docker compose logs -f   # should show "Logged in as Deadline Bot"
```

`restart: unless-stopped` brings it back after reboots. Sent reminders and
added deadlines are saved in `./data/`, so restarts don't re-send anything.
After changing `.env`: `docker compose up -d` again.

### Option B: plain Python

Needs Python 3.10+.

```bash
cd deadline-bot
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
# edit .env and fill in the token, channel ID and Moodle link
python bot.py
```

You should see `Logged in as Deadline Bot ... commands synced`. Slash
commands can take a minute to appear in Discord the first time.

### Keep it running (Linux / Raspberry Pi / VPS)

Create `/etc/systemd/system/deadline-bot.service`:

```ini
[Unit]
Description=Le Cyber Sec deadline bot
After=network-online.target

[Service]
WorkingDirectory=/home/USER/deadline-bot
ExecStart=/home/USER/deadline-bot/.venv/bin/python bot.py
Restart=always
User=USER

[Install]
WantedBy=multi-user.target
```

Then `sudo systemctl enable --now deadline-bot` and check logs with
`journalctl -u deadline-bot -f`.

On Windows, a simple option is Task Scheduler → "At log on" → run
`.venv\Scripts\python.exe bot.py` in the bot folder.

## Settings (`.env`)

| Setting | Default | Meaning |
|---|---|---|
| `REMINDER_DAYS` | `7` | Days before to remind. `7,1` adds a "due tomorrow" one |
| `REMINDER_TIME` | `09:00` | Time of day reminders are posted (in `TIMEZONE`) |
| `QUOTE_WEEKENDS` | `1` | Set to `0` to skip the daily quote on Saturday and Sunday |
| `CHECK_INTERVAL_HOURS` | `3` | How often to check Moodle |
| `TIMEZONE` | `Europe/Dublin` | Time zone for dates |
| `DATA_FILE` | `data.json` | Where added deadlines and sent reminders are saved |
| `EXAMS_FILE` | `exams.json` | JSON file containing the editable exam timetable |
| `TRUENAS_URL`, `TRUENAS_API_KEY` | empty | Optional. Adds pool health and TrueNAS alerts to `/server` and `/serveralerts`. A read-only API key is enough |
| `TRUENAS_VERIFY_TLS` | `true` | Set `false` only for a self-signed certificate |
| `SPEEDTEST_COOLDOWN_MINUTES` | `10` | Minutes after a successful or failed test before anyone can start another. Positive whole numbers only. Repeat requests get a private reply with the time remaining and any cached result. Restarting the bot resets the timer. |
| `DISK_ALERT_PCT`, `MEM_ALERT_PCT` | `90`, `95` | Alert when bot storage or RAM pass these |

## Files

- `bot.py`: Discord side (commands, posting)
- `sysmon.py`: `/server`, `/uptime` and NAS alerts
- `deadlines.py`: Moodle parsing and reminder logic
- `exams.json`: exam timetable; edit this file to update exam dates, times, or rooms
- `data.json`: created automatically; back it up if you move hosts

`/deadline export` creates a current calendar **file**; it is not a live
subscription feed. Import the file into a calendar app and export it again
after dates change. Each user's completed deadlines are left out of their
private filters, personal alerts, digest, and calendar export.

## League tables

Both commands read the current English Wikipedia season table on demand and cache it
for 30 minutes. Scores can lag behind matches. If a refresh fails, the bot labels
cached results up to a day old. Seasons switch in July. No extra API key is needed.
`/football table` remains the prediction leaderboard.

For full-colour rows, allow **Attach Files** and **Embed Links**. Docker includes
DejaVu Sans. For plain Python, install DejaVu Sans regular and bold or use the
automatic text fallback with red and yellow markers.

## Development & deployment

Code lives at <https://github.com/DISCORD-Bots-CNSM/deadline-bot>. **Merging to `main`
deploys automatically** to the TrueNAS server:

1. Clone the repo, make a branch, open a pull request.
2. The **Check** job compiles the code and builds the Docker image.
3. When it's merged to `main`, the **Deploy** job runs on the NAS: it copies
   the code into the bot folder and runs `docker compose up -d --build`, then
   checks the container is running.

The server's `.env` (Discord token, Moodle link) and `data/` are never in git
and are never touched by a deploy. To re-deploy without a code change:
**Actions → CI / Deploy → Run workflow**.

### Server setup (one-time, owner only)

The deploy job runs on a self-hosted runner on the NAS (`deploy/runner/`):

1. Set the repo variable `DEPLOY_DIR` (Settings → Secrets and variables →
   Actions → Variables) to the bot folder's absolute path on the NAS.
2. On the NAS: `cd <bot folder>/deploy/runner && cp .env.example .env`,
   fill in `DEPLOY_DIR` and a fresh `RUNNER_TOKEN`, then `docker compose up -d`.
3. The runner should show as **Idle** under Settings → Actions → Runners.
