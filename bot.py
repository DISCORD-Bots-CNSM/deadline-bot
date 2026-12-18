"""Le Cyber Sec deadline bot.

Reads deadlines from a Moodle calendar link, posts a reminder in Discord
before each one is due, and lets people add their own with /deadline add.
Also reads the exam timetable and rates how cooked everyone is.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import random
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

import ctf
import hangout
import football
import sysmon
import helpmenu
from deadlines import (Deadline, Store, deadlines_to_ical, find_moved,
                       load_exams, parse_due, parse_moodle_ical,
                       pending_reminders, personal_reminders_due, prune)

load_dotenv()
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("deadline-bot")

TOKEN = os.environ["DISCORD_TOKEN"]
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
MOODLE_URL = os.environ.get("MOODLE_ICAL_URL", "").strip()
REMINDER_DAYS = [int(x) for x in os.environ.get("REMINDER_DAYS", "7").split(",")]
CHECK_HOURS = float(os.environ.get("CHECK_INTERVAL_HOURS", "3"))
TZ = ZoneInfo(os.environ.get("TIMEZONE", "Europe/Dublin"))
# Time of day the "N days before" reminders go out, e.g. REMINDER_TIME=09:00
_hour, _, _minute = os.environ.get("REMINDER_TIME", "09:00").partition(":")
REMINDER_AT = time(int(_hour), int(_minute or 0))
# Set QUOTE_WEEKENDS=0 to skip the daily quote prompt/post on Saturday and Sunday
QUOTE_WEEKENDS = os.environ.get("QUOTE_WEEKENDS", "1").strip().lower() not in (
    "0", "false", "no", "off")
STORE = Store(Path(os.environ.get("DATA_FILE", "data.json")))
EXAMS = load_exams(Path(os.environ.get("EXAMS_FILE", "exams.json")))

LIST_LIMIT = 15
EMBED_LIMIT = 4000  # Discord caps embed descriptions at 4096 characters

# ------------------------------------------------------------ exam timetable
EXAM_REMINDER_DAYS = [14, 7, 1]
GOOD_LUCK_AT = time(8, 0)       # exam-morning message
WEEKLY_REPORT_AT = time(9, 0)   # Monday cooked report
DIGEST_AT = time(8, 0)
QUOTE_PROMPT_AT = time(10, 0)
QUOTE_POST_AT = time(13, 0)
QUOTE_POST_GRACE_END_AT = time(13, 15)
QUOTE_SCHEDULE = [time(10, 0, tzinfo=TZ), time(13, 0, tzinfo=TZ)]


def exam_deadlines() -> list[Deadline]:
    out = []
    for exam in EXAMS:
        due = datetime.strptime(exam["start"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        out.append(Deadline(
            f"exam:{exam['code']}", f"🎓 EXAM: {exam['name']}", due,
            f"{exam['room']} · ends {exam['end']}", "exam"))
    return out


def exam_windows() -> list[tuple[str, str, datetime, datetime]]:
    """(name, code, start, end) for each exam."""
    out = []
    for exam in EXAMS:
        start = datetime.strptime(exam["start"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        hour, minute = (int(value) for value in exam["end"].split(":"))
        out.append((
            exam["name"], exam["code"], start,
            start.replace(hour=hour, minute=minute)))
    return out


POLL_WINDOW = timedelta(hours=8)  # post the poll up to 8h after an exam ends
POLL_CHOICES = [("😎", "Nailed it"), ("😐", "Survived"), ("💀", "Cooked")]


class DeadlineBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self) -> None:
        # Runs once per start. on_ready also fires after every reconnect, and
        # re-syncing commands each time wastes requests and can hit rate limits.
        self.tree.add_command(deadline)
        self.tree.add_command(cooked_cmd)
        self.tree.add_command(exams_cmd)
        self.tree.add_command(excuse_cmd)
        self.tree.add_command(freedom_cmd)
        self.tree.add_command(quote_cmd)
        self.tree.add_command(dailyquote_cmd)
        self.add_dynamic_items(DeadlineAction, PollButton)
        ctf.setup(self, STORE, TZ)  # CTF of the day (ctf.py)
        hangout.setup(self, STORE)  # /eat /hangout /addspot (hangout.py)
        football.setup(self, STORE)  # /motor /united + match alerts (football.py)
        sysmon.setup(self, STORE)  # /server /uptime + NAS alerts (sysmon.py)
        helpmenu.setup(self)  # /help + hides owner toggles (helpmenu.py)
        synced = await self.tree.sync()
        log.info("%d commands synced", len(synced))
        check_loop.start()
        quote_loop.start()


client = DeadlineBot()
tree = client.tree

moodle_cache: list[Deadline] = []
last_fetch: datetime | None = None
last_error: str | None = None


def deadline_key(deadline: Deadline) -> str:
    return hashlib.sha256(deadline.uid.encode()).hexdigest()[:24]


class DeadlineAction(discord.ui.DynamicItem[discord.ui.Button],
                     template=r"deadline:(done|snooze):([0-9a-f]{24})(?::([13]))?"):
    def __init__(self, action: str, key: str, days: int | None = None):
        self.action = action
        self.key = key
        self.days = days
        if action == "done":
            label, style, custom_id = "Done", discord.ButtonStyle.success, f"deadline:done:{key}"
        else:
            label = f"Snooze {days}d"
            style = discord.ButtonStyle.secondary
            custom_id = f"deadline:snooze:{key}:{days}"
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction,
                             item: discord.ui.Button,
                             match: re.Match[str]) -> "DeadlineAction":
        days = int(match.group(3)) if match.group(3) else None
        return cls(match.group(1), match.group(2), days)

    async def callback(self, interaction: discord.Interaction) -> None:
        deadline = next(
            (item for item in all_deadlines() if deadline_key(item) == self.key),
            None)
        if deadline is None:
            await interaction.response.send_message(
                "That deadline is no longer available.", ephemeral=True)
            return
        if self.action == "done":
            STORE.mark_completed(interaction.user.id, deadline.uid)
            await interaction.response.send_message(
                f"✅ Marked **{deadline.title}** done for you.", ephemeral=True)
            return
        if deadline.due <= datetime.now(TZ):
            await interaction.response.send_message(
                "That deadline has already passed.", ephemeral=True)
            return
        if STORE.completed(interaction.user.id, deadline.uid):
            await interaction.response.send_message(
                "You already marked that deadline done.", ephemeral=True)
            return
        until = datetime.now(TZ) + timedelta(days=self.days or 1)
        STORE.snooze(interaction.user.id, deadline.uid, until)
        await interaction.response.send_message(
            f"⏰ Snoozed **{deadline.title}** until <t:{int(until.timestamp())}:F>.",
            ephemeral=True)


def deadline_view(deadline: Deadline) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    key = deadline_key(deadline)
    view.add_item(DeadlineAction("done", key))
    view.add_item(DeadlineAction("snooze", key, 1))
    view.add_item(DeadlineAction("snooze", key, 3))
    return view


# ------------------------------------------------------------------ helpers

async def fetch_moodle() -> bool:
    """Download the Moodle calendar. Keeps the old list if Moodle is down.
    Returns True on success."""
    global moodle_cache, last_fetch, last_error
    if not MOODLE_URL:
        return False
    try:
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(MOODLE_URL) as r:
                r.raise_for_status()
                body = await r.read()
        moodle_cache = parse_moodle_ical(body, TZ)
        last_fetch = datetime.now(TZ)
        last_error = None
        log.info("Moodle: %d events", len(moodle_cache))
        return True
    except Exception as e:  # network blip, Moodle maintenance, bad token...
        # Only log the error type and HTTP status: aiohttp's message includes
        # the full URL, which contains the private Moodle authtoken.
        status = getattr(e, "status", None)
        last_error = type(e).__name__ + (f" (HTTP {status})" if status else "")
        log.warning("Could not fetch Moodle calendar: %s", last_error)
        return False


def all_deadlines() -> list[Deadline]:
    return moodle_cache + STORE.manual_deadlines() + exam_deadlines()


def upcoming() -> list[Deadline]:
    now = datetime.now(TZ)
    return sorted((d for d in all_deadlines() if d.due > now), key=lambda d: d.due)


def short_id(d: Deadline) -> int:
    return int(d.uid.split(":")[1])


def describe(d: Deadline) -> str:
    course = f" · {d.course}" if d.course else ""
    tag = f" ✍️ `#{short_id(d)}`" if d.source == "manual" else ""
    verb = "Starts" if d.source == "exam" else "Due"
    return f"**{d.title}**{tag}{course}\n{verb} <t:{d.unix}:F> (<t:{d.unix}:R>)"


def reminder_embed(d: Deadline, days: int) -> discord.Embed:
    # Base the heading on the real time left, not on which reminder fired
    # (if the bot was offline, a "7 days" reminder can go out much later).
    now = datetime.now(TZ)
    days_left = (d.due.date() - now.date()).days
    what = "Exam" if d.source == "exam" else "Due"
    if days_left <= 0:
        head, colour = f"⚠️ {what} today!", discord.Colour.red()
    elif days_left == 1:
        head, colour = f"⚠️ {what} tomorrow!", discord.Colour.red()
    elif days_left < 6:
        head, colour = f"⏰ {what} in {days_left} days", discord.Colour.orange()
    elif days_left <= 8:
        head, colour = f"⏰ {what} in about a week", discord.Colour.gold()
    else:
        head, colour = f"📚 {what} in {days_left} days", discord.Colour.blurple()
    e = discord.Embed(title=head, description=describe(d), colour=colour)
    footer = {"manual": "Added with /deadline add", "exam": "Exam timetable"}
    e.set_footer(text=footer.get(d.source, "From Moodle"))
    return e


async def get_channel() -> discord.abc.Messageable | None:
    ch = client.get_channel(CHANNEL_ID)
    if ch is None:
        try:
            ch = await client.fetch_channel(CHANNEL_ID)
        except discord.DiscordException as e:
            log.error("Can't find channel %s: %s", CHANNEL_ID, e)
            return None
    return ch


def can_remove(user: discord.abc.User, entry: dict) -> bool:
    """The person who added it, or the server owner."""
    owner = entry.get("added_by_id")
    if owner is None or owner == user.id:  # entries from before this was tracked
        return True
    guild = getattr(user, "guild", None)
    return guild is not None and guild.owner_id == user.id


# -------------------------------------------------------------- cooked meter

WEIGHT_RE = re.compile(r"\((\d{1,3})\s*%\)")
LEVELS = [  # (upper bound, emoji, name, prognosis lines)
    (15, "🧊", "Chilling", [
        "Touch grass while you still can.",
        "Suspiciously calm. Check Moodle again.",
    ]),
    (35, "🍞", "Lightly toasted", [
        "A bit warm. Nothing a coffee can't fix.",
        "Manageable, if you start before 11pm the night before.",
    ]),
    (55, "🥩", "Medium rare", [
        "Starting to sizzle. Maybe close Discord?",
        "Time to actually open the lecture slides.",
    ]),
    (75, "🔥", "Cooked", [
        "Library is your new home.",
        "Sleep schedule: optional.",
    ]),
    (90, "💀", "Absolutely cooked", [
        "Prognosis: no sleep, energy drinks.",
        "Your future self called. He's not okay.",
    ]),
    (101, "☠️", "Burnt to a crisp", [
        "It was nice knowing you all.",
        "Pray. Then revise. Mostly revise.",
    ]),
]


def cooked_score(items: list[Deadline], now: datetime) -> tuple[int, int, int]:
    """Return (percent, deadlines this week, exams in the next 2 weeks).

    Deadlines count for the next 7 days, exams for the next 14. Each one
    weighs more the closer it is; bigger assignments ("(20%)" in the Moodle
    title) weigh more, and exams weigh the most.
    """
    score, n_dead, n_exam = 0.0, 0, 0
    for d in items:
        days = (d.due - now).total_seconds() / 86400
        if days <= 0:
            continue
        if d.source == "exam":
            window, weight = 14, 24
            if days > window:
                continue
            n_exam += 1
        else:
            window = 7
            if days > window:
                continue
            m = WEIGHT_RE.search(d.title)
            weight = 8 + (min(int(m.group(1)), 100) / 4 if m else 4)
            n_dead += 1
        closeness = max(0.3, 1 - days / window)
        score += weight * closeness
    return min(100, round(score)), n_dead, n_exam


def cooked_embed(now: datetime | None = None, title: str = "🔥 Cooked meter"
                 ) -> discord.Embed:
    now = now or datetime.now(TZ)
    items = upcoming()
    pct, n_dead, n_exam = cooked_score(items, now)
    emoji, name, lines = next((e, n, l) for b, e, n, l in LEVELS if pct < b)
    filled = round(pct / 10)
    bar = "🟥" * filled + "⬛" * (10 - filled)
    parts = [f"{bar}\n**{pct}% · {emoji} {name}**", ""]
    bits = []
    if n_dead:
        bits.append(f"{n_dead} deadline{'s' * (n_dead != 1)} this week")
    if n_exam:
        bits.append(f"{n_exam} exam{'s' * (n_exam != 1)} in the next 2 weeks")
    parts.append(", ".join(bits) + "." if bits else "Nothing due soon.")
    if items:
        nxt = items[0]
        parts.append(f"Next up: **{nxt.title}** <t:{nxt.unix}:R>")
    parts += ["", f"*{random.choice(lines)}*"]
    colour = discord.Colour.from_rgb(min(255, 60 + pct * 2), max(0, 200 - pct * 2), 40)
    return discord.Embed(title=title, description="\n".join(parts), colour=colour)


# --------------------------------------------------------------- main loop

async def deliver(ch: discord.abc.Messageable, keys: list[str], **kwargs) -> bool:
    """Post a message and only then remember it as sent, so a failed post is
    retried on the next check instead of being lost."""
    try:
        await ch.send(**kwargs)
    except discord.DiscordException as e:
        log.warning("Couldn't post notification (will retry): %s", e)
        return False
    STORE.mark_sent(keys)
    return True


def due_digest_users(now: datetime) -> list[int]:
    if now.time() < DIGEST_AT:
        return []
    sent = set(STORE.data["digest_sent"])
    return [
        int(user_id) for user_id, settings in STORE.data["users"].items()
        if settings.get("digest")
        and f"{user_id}|{now.date().isoformat()}" not in sent
    ]


quote_schedule_lock = asyncio.Lock()


async def send_due_quotes(now: datetime) -> None:
    async with quote_schedule_lock:
        if not STORE.data.get("quotes_enabled", True):
            return  # turned off with /dailyquote
        if not QUOTE_WEEKENDS and now.weekday() >= 5:
            return
        prompt_key = f"quote-prompt|{now.date().isoformat()}|v1"
        post_key = f"quote-post|{now.date().isoformat()}|v1"
        current_time = now.time()
        prompt = (QUOTE_PROMPT_AT <= current_time < QUOTE_POST_AT
                  and prompt_key not in STORE.data["sent"])
        post = (QUOTE_POST_AT <= current_time < QUOTE_POST_GRACE_END_AT
                and post_key not in STORE.data["sent"])
        if not (prompt or post):
            return

        ch = await get_channel()
        if ch is None:
            log.error("Skipped daily quote messages; channel unavailable")
            return
        if prompt:
            await ch.send(
                "@everyone Good morning! Submit your quote of the day with "
                "`/quote` before 1pm. One random submission will be posted here "
                "at 1pm.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=True, users=False, roles=False))
            STORE.mark_sent([prompt_key])
            STORE.save()
        if post:
            quotes = STORE.quotes_for_day(now.date())
            if quotes:
                quote = random.choice(quotes)
                formatted = quote["text"].replace("\n", "\n> ")
                embed = discord.Embed(
                    title="💬 Quote of the day",
                    description=f"> {formatted}\n\n— {quote['author']}",
                    colour=discord.Colour.blurple())
                await ch.send(
                    embed=embed, allowed_mentions=discord.AllowedMentions.none())
            else:
                await ch.send("No quotes were submitted today.")
            STORE.mark_sent([post_key])
            STORE.save()


check_lock = asyncio.Lock()


async def run_check() -> None:
    # The 15-minute loop and /deadline refresh must not run at the same time
    async with check_lock:
        await _run_check()


async def _run_check() -> None:
    now = datetime.now(TZ)
    if last_fetch is None or now - last_fetch >= timedelta(hours=CHECK_HOURS):
        await fetch_moodle()

    deadlines = all_deadlines()
    moved = find_moved(deadlines, STORE, now)
    reminders = pending_reminders([d for d in deadlines if d.source != "exam"],
                                  STORE, now, REMINDER_DAYS, REMINDER_AT)
    exam_reminders = pending_reminders([d for d in deadlines if d.source == "exam"],
                                       STORE, now, EXAM_REMINDER_DAYS, REMINDER_AT)
    # First time this timetable is seen: post it once instead of one reminder
    # per exam (those reminders are marked sent together with the timetable).
    exams = exam_deadlines()
    announce_keys: list[str] = []
    if exams:
        announce_key = f"exams-announced|{exams[0].due.isoformat()}|v1"
        if STORE.unsent(announce_key):
            announce_keys = [announce_key] + [
                key for _, _, keys in exam_reminders for key in keys]
    announce = bool(announce_keys)
    if not announce:
        reminders += exam_reminders

    # Exam-morning good luck (once per exam, from 8am until it starts)
    luck = [(d, f"{d.uid}|{d.due.isoformat()}|luck") for d in exams
            if d.due.date() == now.date() and now.time() >= GOOD_LUCK_AT
            and now < d.due]
    luck = [(d, key) for d, key in luck if STORE.unsent(key)]

    # "How did it go?" poll once each exam ends
    polls = [(name, code, f"exam:{code}|{end.isoformat()}|poll")
             for name, code, start, end in exam_windows()
             if end <= now < end + POLL_WINDOW]
    polls = [(name, code, key) for name, code, key in polls if STORE.unsent(key)]

    # Celebration when the last exam ends
    windows = exam_windows()
    last_end = max((w[3] for w in windows), default=None)
    freedom_key = f"freedom|{last_end.isoformat()}|party" if last_end else None
    freedom = bool(
        last_end and last_end <= now < last_end + timedelta(hours=12)
        and STORE.unsent(freedom_key))

    # Monday-morning cooked report (once per week)
    weekly_key = None
    if now.weekday() == 0 and now.time() >= WEEKLY_REPORT_AT:
        stamp = datetime.combine(now.date(), WEEKLY_REPORT_AT, tzinfo=TZ)
        key = f"weekly-cooked|{stamp.isoformat()}|report"
        if STORE.unsent(key):
            weekly_key = key

    personal = personal_reminders_due(deadlines, STORE, now, REMINDER_AT)
    digest_users = due_digest_users(now)
    prune(STORE, now)
    STORE.save()  # also the heartbeat the Docker healthcheck watches

    public = moved or reminders or luck or weekly_key or announce or polls or freedom
    if not (public or personal or digest_users):
        await send_due_quotes(now)
        return
    if public:
        ch = await get_channel()
        if ch is None:
            log.error("Skipped public deadline notifications; channel unavailable")
            # Nothing was marked sent, so reminders retry. Forget the new due
            # dates too, so "moved" notices aren't swallowed.
            for d, old in moved:
                STORE.data["known"][d.uid] = old.isoformat()
        else:
            for d, old in moved:
                ok = await deliver(ch, [], embed=discord.Embed(
                    title="📅 Deadline moved",
                    description=f"{describe(d)}\nWas: <t:{int(old.timestamp())}:F>",
                    colour=discord.Colour.blue()))
                if not ok:
                    STORE.data["known"][d.uid] = old.isoformat()
            if announce:
                await deliver(
                    ch, announce_keys,
                    embed=exams_embed(now, "🎓 Exams are coming! Here's the timetable"))
            for d, days, keys in reminders:
                await deliver(ch, keys, embed=reminder_embed(d, days),
                              view=deadline_view(d))
            for d, key in luck:
                await deliver(ch, [key], embed=discord.Embed(
                    title="🍀 Good luck today!",
                    description=(f"{describe(d)}\n\nBring your **student card**, a pen, "
                                 "and get there 15 minutes early. You've got this 💪"),
                    colour=discord.Colour.green()))
            if weekly_key:
                await deliver(ch, [weekly_key],
                              embed=cooked_embed(now, "📊 Monday cooked report"))
            for name, code, key in polls:
                pkey = code.replace(" ", "")
                await deliver(ch, [key], embed=poll_embed(pkey, name),
                              view=poll_view(pkey))
            if freedom:
                await deliver(ch, [freedom_key], embed=freedom_embed(now))

    for user_id, deadline, markers, was_snoozed in personal:
        try:
            user = await client.fetch_user(user_id)
            await user.send(embed=reminder_embed(deadline, 0),
                            view=deadline_view(deadline))
        except (discord.Forbidden, discord.NotFound) as e:
            # DMs closed or user gone: retrying every 15 minutes won't help
            log.warning("Can't DM deadline reminder to user %s, skipping: %s",
                        user_id, e)
        except discord.DiscordException as e:
            log.warning("Couldn't DM deadline reminder to user %s: %s", user_id, e)
            continue
        STORE.finish_personal_reminder(user_id, deadline.uid, markers, was_snoozed)

    digest_cutoff = now + timedelta(days=7)
    for user_id in digest_users:
        items = [
            d for d in sorted(deadlines, key=lambda item: item.due)
            if now < d.due <= digest_cutoff and not STORE.completed(user_id, d.uid)
        ]
        description = "\n\n".join(describe(d) for d in items[:LIST_LIMIT])
        if len(items) > LIST_LIMIT:
            description += f"\n\n+{len(items) - LIST_LIMIT} more later"
        if len(description) > EMBED_LIMIT:
            description = description[:EMBED_LIMIT - 3].rsplit("\n", 1)[0] + "..."
        embed = discord.Embed(
            title="📅 Your next 7 days",
            description=description or "Nothing due in the next 7 days. Enjoy it!",
            colour=discord.Colour.blurple())
        try:
            user = await client.fetch_user(user_id)
            await user.send(embed=embed)
        except (discord.Forbidden, discord.NotFound) as e:
            log.warning("Can't DM daily digest to user %s, skipping today: %s",
                        user_id, e)
        except discord.DiscordException as e:
            log.warning("Couldn't DM daily digest to user %s: %s", user_id, e)
            continue
        STORE.mark_digest_sent(user_id, now.date())
    STORE.save()
    await send_due_quotes(now)


@tasks.loop(minutes=15)
async def check_loop() -> None:
    # An unhandled error here would stop the loop for good, and reminders
    # would silently stop while the bot still looked online. Log and carry on.
    try:
        await run_check()
    except Exception:
        log.exception("Reminder check failed; will retry next round")


@check_loop.before_loop
async def before_loop() -> None:
    await client.wait_until_ready()
    # First run: remember current dates without announcing "moved" for all
    await fetch_moodle()
    find_moved(all_deadlines(), STORE, datetime.now(TZ))
    STORE.save()


@tasks.loop(time=QUOTE_SCHEDULE)
async def quote_loop() -> None:
    try:
        await send_due_quotes(datetime.now(TZ))
    except Exception:
        log.exception("Daily quote posting failed; the reminder check will retry")


@quote_loop.before_loop
async def before_quote_loop() -> None:
    await client.wait_until_ready()


# ------------------------------------------------------------ slash commands

deadline = app_commands.Group(name="deadline", description="College deadlines")
alerts_group = app_commands.Group(name="alerts", description="Manage personal DM reminders")
digest_group = app_commands.Group(name="digest", description="Manage your daily DM digest")
deadline.add_command(alerts_group)
deadline.add_command(digest_group)


@app_commands.command(name="quote", description="Submit your quote of the day")
@app_commands.describe(text="Your quote (up to 1000 characters)")
async def quote_cmd(inter: discord.Interaction,
                    text: app_commands.Range[str, 1, 1000]) -> None:
    now = datetime.now(TZ)
    if not STORE.data.get("quotes_enabled", True):
        await inter.response.send_message(
            "Quote of the day is turned off right now.", ephemeral=True)
        return
    if inter.channel_id != CHANNEL_ID:
        await inter.response.send_message(
            f"Submit your quote in <#{CHANNEL_ID}>.", ephemeral=True)
        return
    if not QUOTE_WEEKENDS and now.weekday() >= 5:
        await inter.response.send_message(
            "Quote of the day takes the weekend off; try again on Monday.",
            ephemeral=True)
        return
    if now.time() >= QUOTE_POST_AT:
        await inter.response.send_message(
            "Quote submissions are closed for today; try again tomorrow morning.",
            ephemeral=True)
        return
    text = text.strip()
    if not text:
        await inter.response.send_message("Your quote can't be blank.", ephemeral=True)
        return
    if not STORE.add_quote(now.date(), inter.user.id, inter.user.display_name, text):
        await inter.response.send_message(
            "You already submitted a quote today.", ephemeral=True)
        return
    await inter.response.send_message(
        "✅ Quote saved! One random submission will be posted at 1pm.",
        ephemeral=True)


@app_commands.command(name="dailyquote", description="Turn the daily quote on or off (owner only)")
@app_commands.describe(state="on or off")
@app_commands.choices(state=[app_commands.Choice(name="on", value="on"),
                             app_commands.Choice(name="off", value="off")])
async def dailyquote_cmd(inter: discord.Interaction, state: app_commands.Choice[str]) -> None:
    if inter.guild is None or inter.user.id != inter.guild.owner_id:
        await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
        return
    STORE.data["quotes_enabled"] = state.value == "on"
    STORE.save()
    if state.value == "on":
        msg = "✅ Daily quote is **on**: prompt at 10am, quote posted at 1pm."
    else:
        msg = "🔕 Daily quote is **off**: no more 10am pings or 1pm posts until it's turned back on."
    await inter.response.send_message(msg, ephemeral=True)


async def date_autocomplete(inter: discord.Interaction, current: str
                            ) -> list[app_commands.Choice[str]]:
    today = datetime.now(TZ).date()
    cur = current.strip().lower()
    out = []
    for i in range(0, 120):
        day = today + timedelta(days=i)
        label = ("Today, " if i == 0 else "Tomorrow, " if i == 1 else "") \
            + day.strftime("%a %d %b %Y")
        value = day.strftime("%d/%m/%Y")
        if not cur or cur in label.lower() or value.startswith(cur):
            out.append(app_commands.Choice(name=label, value=value))
        if len(out) == 25:
            break
    if cur and not out:
        # Nothing matched: offer what they typed; the command validates it
        out.append(app_commands.Choice(name=current[:100], value=current[:100]))
    return out


async def time_autocomplete(inter: discord.Interaction, current: str
                            ) -> list[app_commands.Choice[str]]:
    opts = ["09:00", "10:00", "12:00", "13:00", "14:00", "16:00", "17:00",
            "18:00", "20:00", "23:00", "23:59"]
    out = [app_commands.Choice(name=o, value=o) for o in opts
           if o.startswith(current.strip())]
    if current.strip() and not out:
        out = [app_commands.Choice(name=current[:100], value=current[:100])]
    return out[:25]


async def manual_autocomplete(inter: discord.Interaction, current: str
                              ) -> list[app_commands.Choice[int]]:
    out = []
    for m in sorted(STORE.data["manual"], key=lambda m: m["due"]):
        if not can_remove(inter.user, m):
            continue
        due = datetime.fromisoformat(m["due"]).astimezone(TZ)
        label = f"#{m['id']} {m['title']} ({due:%a %d %b %H:%M})"
        if current.lower() in label.lower():
            out.append(app_commands.Choice(name=label[:100], value=m["id"]))
    return out[:25]


@deadline.command(name="add", description="Add a deadline that isn't on Moodle")
@app_commands.describe(title="What's due, e.g. Networking lab report",
                       date="Pick a date, or type 12/12/2026, 12/12, tomorrow, fri",
                       time="Due time, e.g. 17:00 or 5pm (default 23:59)")
@app_commands.autocomplete(date=date_autocomplete, time=time_autocomplete)
async def add_cmd(inter: discord.Interaction,
                  title: app_commands.Range[str, 1, 200], date: str,
                  time: str | None = None) -> None:
    try:
        due = parse_due(date, time, TZ)
    except ValueError as e:
        await inter.response.send_message(f"❌ {e}", ephemeral=True)
        return
    if due <= datetime.now(TZ):
        await inter.response.send_message("❌ That date is in the past.",
                                          ephemeral=True)
        return
    d = STORE.add_manual(title.strip(), due, inter.user.display_name, inter.user.id)
    log.info("Deadline #%s added by %s (%s), due %s", short_id(d),
             inter.user, inter.user.id, due.isoformat())
    find_moved([d], STORE, datetime.now(TZ))
    STORE.save()
    e = discord.Embed(title="✅ Deadline added", description=describe(d),
                      colour=discord.Colour.green())
    e.set_footer(text=f"Added by {inter.user.display_name} · "
                      "undo with /deadline remove")
    await inter.response.send_message(embed=e)


@deadline.command(name="list", description="Show upcoming deadlines")
@app_commands.describe(private="Only show the list to you (default: no)")
async def list_cmd(inter: discord.Interaction, private: bool = False) -> None:
    items = upcoming()
    if private:
        items = [d for d in items if not STORE.completed(inter.user.id, d.uid)]
    if not items:
        await inter.response.send_message("🎉 Nothing due. Enjoy it while it lasts.",
                                          ephemeral=private)
        return
    lines, length = [], 0
    for d in items[:LIST_LIMIT]:
        line = describe(d)
        if length + len(line) + 2 > EMBED_LIMIT:
            break
        lines.append(line)
        length += len(line) + 2
    e = discord.Embed(title="📅 Upcoming deadlines",
                      description="\n\n".join(lines),
                      colour=discord.Colour.blurple())
    footer = []
    if len(items) > len(lines):
        footer.append(f"+{len(items) - len(lines)} more later")
    if last_fetch:
        footer.append(f"Moodle checked {last_fetch:%a %d %b %H:%M}")
    if last_error:
        footer.append("⚠ last Moodle check failed")
    if footer:
        e.set_footer(text=" · ".join(footer))
    await inter.response.send_message(embed=e, ephemeral=private)


async def send_filtered_deadlines(inter: discord.Interaction, cutoff: datetime,
                                  label: str) -> None:
    now = datetime.now(TZ)
    items = [
        d for d in upcoming()
        if d.due <= cutoff
        and not STORE.completed(inter.user.id, d.uid)
    ]
    if not items:
        await inter.response.send_message(
            f"🎉 Nothing due {label}.", ephemeral=True)
        return
    lines = []
    for deadline in items[:LIST_LIMIT]:
        line = describe(deadline)
        if len("\n\n".join(lines + [line])) > EMBED_LIMIT:
            break
        lines.append(line)
    if len(items) > len(lines):
        more = f"+{len(items) - len(lines)} more later"
        if len("\n\n".join(lines + [more])) <= EMBED_LIMIT:
            lines.append(more)
    embed = discord.Embed(
        title=f"📅 Deadlines due {label}",
        description="\n\n".join(lines),
        colour=discord.Colour.blurple())
    await inter.response.send_message(embed=embed, ephemeral=True)


@deadline.command(name="today", description="Show deadlines due today")
async def today_cmd(inter: discord.Interaction) -> None:
    tomorrow = datetime.combine(
        datetime.now(TZ).date() + timedelta(days=1), time.min, tzinfo=TZ)
    await send_filtered_deadlines(inter, tomorrow, "today")


@deadline.command(name="week", description="Show deadlines due in the next 7 days")
async def week_cmd(inter: discord.Interaction) -> None:
    await send_filtered_deadlines(
        inter, datetime.now(TZ) + timedelta(days=7), "in the next 7 days")


@deadline.command(name="export", description="Download your upcoming deadlines as an .ics calendar")
async def export_cmd(inter: discord.Interaction) -> None:
    items = [
        d for d in upcoming()
        if not STORE.completed(inter.user.id, d.uid)
    ]
    attachment = discord.File(
        io.BytesIO(deadlines_to_ical(items)), filename="deadlines.ics")
    await inter.response.send_message(
        "Import this file into Google Calendar, Apple Calendar, or Outlook. "
        "Run `/deadline export` again to get an updated copy.",
        file=attachment, ephemeral=True)


@alerts_group.command(name="enable", description="Turn on personal deadline DMs")
@app_commands.describe(days="Reminder days before due, comma-separated (default: 7,1)")
async def alerts_enable_cmd(inter: discord.Interaction, days: str = "7,1") -> None:
    try:
        values = [int(value.strip()) for value in days.split(",")]
        if not values or any(value < 1 or value > 365 for value in values):
            raise ValueError
    except ValueError:
        await inter.response.send_message(
            "❌ Enter comma-separated days from 1 to 365, for example `7,1`.",
            ephemeral=True)
        return
    STORE.set_user_alerts(inter.user.id, True, values)
    # Only remind about thresholds still ahead, not a DM per existing deadline
    STORE.baseline_personal_alerts(
        inter.user.id, all_deadlines(), datetime.now(TZ), REMINDER_AT)
    await inter.response.send_message(
        f"✅ Personal DMs enabled ({', '.join(map(str, sorted(set(values), reverse=True)))} "
        "days before deadlines). Make sure you can receive DMs from this server.",
        ephemeral=True)


@alerts_group.command(name="disable", description="Turn off personal deadline DMs")
async def alerts_disable_cmd(inter: discord.Interaction) -> None:
    STORE.set_user_alerts(inter.user.id, False)
    await inter.response.send_message("Personal deadline DMs are off.", ephemeral=True)


@alerts_group.command(name="status", description="Show your personal deadline DM settings")
async def alerts_status_cmd(inter: discord.Interaction) -> None:
    settings = STORE.user_settings(inter.user.id)
    days = ", ".join(map(str, settings.get("reminder_days", [7, 1])))
    await inter.response.send_message(
        f"Personal deadline DMs: **{'on' if settings.get('alerts') else 'off'}** "
        f"(reminders: {days} days before).",
        ephemeral=True)


@digest_group.command(name="enable", description="Get a daily DM with your next 7 days")
async def digest_enable_cmd(inter: discord.Interaction) -> None:
    STORE.set_user_digest(inter.user.id, True)
    await inter.response.send_message(
        f"✅ Daily digest enabled. It arrives around {DIGEST_AT:%H:%M} "
        f"{TZ.key} with deadlines due in the next 7 days.",
        ephemeral=True)


@digest_group.command(name="disable", description="Turn off your daily deadline digest")
async def digest_disable_cmd(inter: discord.Interaction) -> None:
    STORE.set_user_digest(inter.user.id, False)
    await inter.response.send_message("Your daily digest is off.", ephemeral=True)


@digest_group.command(name="status", description="Show your daily digest setting")
async def digest_status_cmd(inter: discord.Interaction) -> None:
    enabled = STORE.user_settings(inter.user.id).get("digest")
    await inter.response.send_message(
        f"Daily digest: **{'on' if enabled else 'off'}** "
        f"(around {DIGEST_AT:%H:%M} {TZ.key}).",
        ephemeral=True)


@deadline.command(name="remove", description="Remove a deadline you added")
@app_commands.describe(id="Start typing to pick a deadline you added")
@app_commands.autocomplete(id=manual_autocomplete)
async def remove_cmd(inter: discord.Interaction, id: int) -> None:
    entry = STORE.get_manual(id)
    if entry is None:
        await inter.response.send_message(
            "❌ No added deadline with that number. (Moodle ones can't be "
            "removed here.)", ephemeral=True)
        return
    if not can_remove(inter.user, entry):
        await inter.response.send_message(
            f"❌ Only {entry.get('added_by', 'the person who added it')} or "
            "the server owner can remove that one.", ephemeral=True)
        return
    STORE.remove_manual(id)
    log.info("Deadline #%s (%s) removed by %s (%s)", id, entry["title"],
             inter.user, inter.user.id)
    await inter.response.send_message(f"🗑️ Removed **{entry['title']}** (#{id}).")


@deadline.command(name="refresh", description="Check Moodle right now")
@app_commands.checks.cooldown(1, 60, key=lambda i: i.guild_id)
async def refresh_cmd(inter: discord.Interaction) -> None:
    await inter.response.defer(thinking=True, ephemeral=True)
    ok = await fetch_moodle()
    try:
        await run_check()
    except Exception:
        log.exception("Manual refresh: reminder check failed")
        await inter.followup.send(
            "⚠️ Checked Moodle, but the reminder check hit an error. "
            "It's in the logs and the bot will retry automatically.")
        return
    n = sum(1 for d in moodle_cache if d.due > datetime.now(TZ))
    if ok:
        await inter.followup.send(f"🔄 Checked Moodle: {n} upcoming deadlines.")
    else:
        await inter.followup.send(
            f"⚠️ Couldn't reach Moodle right now; using the last saved list "
            f"({n} upcoming). The bot retries automatically.")


@deadline.command(name="help", description="How to use the deadline bot")
async def help_cmd(inter: discord.Interaction) -> None:
    days = ", ".join(str(d) for d in sorted(REMINDER_DAYS, reverse=True))
    e = discord.Embed(title="📘 Deadline bot", colour=discord.Colour.blurple(),
                      description=(
        f"Deadlines come from Moodle automatically (checked every "
        f"{CHECK_HOURS:g}h). Reminders go to <#{CHANNEL_ID}> {days} day(s) "
        "before each one, and when a due date moves. Exams get reminders "
        "14, 7 and 1 day before, a good-luck message that morning, and a 'how did it go?' poll after.\n\n"
        "**/deadline list** – what's coming up (`private: True` shows only you)\n"
        "**/deadline add** – add something that isn't on Moodle. Pick the date "
        "from the suggestions, or type `12/12`, `tomorrow`, `fri`…\n"
        "**/deadline today** or **/deadline week** – private quick filters\n"
        "**/deadline alerts enable|disable|status** – personal reminder DMs\n"
        "**/deadline digest enable|disable|status** – daily 7-day summary DM\n"
        "**/quote** – submit your quote of the day before 1pm\n"
        "**/deadline export** – download an up-to-date `.ics` calendar file\n"
        "**/deadline remove** – remove one you added (pick it from the list)\n"
        "**/deadline refresh** – check Moodle now\n"
        "**/exams** – exam timetable with countdowns\n"
        "**/cooked** – how cooked are we? 🔥\n"
        "**/excuse** – an official excuse for a late assignment 🎲\n"
        "**/freedom** – countdown to the end of exams 🕊️"))
    await inter.response.send_message(embed=e, ephemeral=True)


@app_commands.command(name="cooked", description="How cooked are we? 🔥")
async def cooked_cmd(inter: discord.Interaction) -> None:
    await inter.response.send_message(embed=cooked_embed())


def exams_embed(now: datetime | None = None,
                title: str = "🎓 Exam timetable") -> discord.Embed:
    now = now or datetime.now(TZ)
    lines = []
    for exam, d in zip(EXAMS, exam_deadlines()):
        if d.due < now - timedelta(hours=3):
            lines.append(f"~~{exam['name']}~~ ✅")
            continue
        lines.append(f"**{exam['name']}** · {exam['code']}\n"
                     f"<t:{d.unix}:F> – {exam['end']} · {exam['room']}\n"
                     f"Starts <t:{d.unix}:R>")
    e = discord.Embed(title=title, description="\n\n".join(lines),
                      colour=discord.Colour.purple())
    e.set_footer(text="Reminders 14, 7 and 1 day before · good-luck message "
                      "on the morning · /cooked to see how bad it is")
    return e


@app_commands.command(name="exams", description="Exam timetable with countdowns")
async def exams_cmd(inter: discord.Interaction) -> None:
    await inter.response.send_message(embed=exams_embed())


# ------------------------------------------------------- after-exam polls

def poll_embed(key: str, name: str) -> discord.Embed:
    votes = STORE.data.get("polls", {}).get(key, {})
    counts = [sum(1 for v in votes.values() if v == i)
              for i in range(len(POLL_CHOICES))]
    total = sum(counts)
    lines = []
    for (emoji, label), n in zip(POLL_CHOICES, counts):
        bar = "█" * round(10 * n / total) if total else ""
        lines.append(f"{emoji} **{label}** {bar} {n}")
    e = discord.Embed(title=f"✅ {name} is done!",
                      description="How did it go?\n\n" + "\n".join(lines),
                      colour=discord.Colour.teal())
    e.set_footer(text=f"{total} vote{'s' * (total != 1)} · tap to vote, tap again to change")
    return e


class PollButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"poll:(?P<key>[A-Za-z0-9]+):(?P<choice>[0-9])"):
    def __init__(self, key: str, choice: int) -> None:
        emoji, label = POLL_CHOICES[choice]
        super().__init__(discord.ui.Button(
            label=label, emoji=emoji, style=discord.ButtonStyle.secondary,
            custom_id=f"poll:{key}:{choice}"))
        self.key, self.choice = key, choice

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction,
                             item: discord.ui.Button, match) -> "PollButton":
        return cls(match["key"], int(match["choice"]))

    async def callback(self, inter: discord.Interaction) -> None:
        if self.choice >= len(POLL_CHOICES):
            return
        STORE.data.setdefault("polls", {}).setdefault(self.key, {})[
            str(inter.user.id)] = self.choice
        STORE.save()
        name = next(
            (exam["name"] for exam in EXAMS
             if exam["code"].replace(" ", "") == self.key),
            self.key)
        await inter.response.edit_message(embed=poll_embed(self.key, name))


def poll_view(key: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for i in range(len(POLL_CHOICES)):
        view.add_item(PollButton(key, i))
    return view


# ------------------------------------------------------------------ /freedom

def freedom_embed(now: datetime | None = None) -> discord.Embed:
    now = now or datetime.now(TZ)
    windows = exam_windows()
    if not windows:
        return discord.Embed(title="🕊️ No exams on the timetable. Freedom!")
    last_name, _, _, last_end = max(windows, key=lambda w: w[3])
    done = sum(1 for w in windows if w[3] <= now)
    if now >= last_end:
        e = discord.Embed(
            title="🎉 EXAMS ARE OVER 🎉",
            description=(f"All {len(windows)} exams done. You are **free**. 🕊️\n\n"
                         "Go outside. Sleep. Touch grass. Uninstall Moodle "
                         "(don't actually)."),
            colour=discord.Colour.gold())
        return e
    t = int(last_end.timestamp())
    bar = "🟩" * done + "⬜" * (len(windows) - done)
    nxt = next((w for w in sorted(windows, key=lambda w: w[2]) if w[3] > now), None)
    lines = [f"Freedom <t:{t}:R>, when **{last_name}** ends (<t:{t}:f>)",
             "", f"{bar} {done}/{len(windows)} exams done"]
    if nxt and nxt[0] != last_name:
        lines.append(f"Next: **{nxt[0]}** <t:{int(nxt[2].timestamp())}:R>")
    return discord.Embed(title="🕊️ Countdown to freedom", description="\n".join(lines),
                         colour=discord.Colour.green())


@app_commands.command(name="freedom", description="Countdown to the end of exams 🕊️")
async def freedom_cmd(inter: discord.Interaction) -> None:
    await inter.response.send_message(embed=freedom_embed())


# ------------------------------------------------------------------ /excuse

EXCUSE_OPENERS = [
    "Sorry it's late,", "Unfortunately,", "In my defence,",
    "I would have submitted on time, but", "As you can probably guess,",
    "Before you deduct marks,", "Long story short,",
]
EXCUSES = [
    "my router achieved sentience and refused to forward my packets",
    "my laptop installed 147 Windows updates at 23:58",
    "Moodle and I are currently not on speaking terms",
    "my assignment was encrypted with AES-256 and I lost the key",
    "a Linux update broke my bootloader and my will to live",
    "I accidentally ran rm -rf ./ in the wrong folder",
    "my cat walked across the keyboard and pushed to production",
    "my DNS couldn't resolve the word 'deadline'",
    "I got stuck in a Vim session and couldn't exit",
    "my code worked on my machine, but my machine stopped working",
    "the bus to Moylish was replaced by a single goat",
    "I was doing penetration testing on my own sleep schedule",
    "my firewall blocked all incoming motivation",
    "I spent 6 hours subnetting my bedroom",
    "I was in a ranked match that lasted 4 days",
    "my VPN said I was in a timezone where it's still yesterday",
    "ChatGPT and I had creative differences",
    "a solar flare flipped exactly the bits that mattered",
    "my assignment is stuck in a TCP retransmission loop",
    "my USB stick has developed trust issues",
    "the dog ate my SSD",
    "I was socially engineered into watching one more episode",
    "Git said 'merge conflict' and I took it personally",
    "my essay got flagged as malware by my own antivirus",
    "I submitted it, but it's still waiting in a print queue at Moylish",
    "I accidentally DDoS'd myself refreshing Moodle",
    "my keyboard's Ctrl, C and V keys all broke at the same time",
    "the Wi-Fi in the library was running on dial-up",
    "I mistook the deadline for a soft suggestion",
    "I was waiting for the Docker container to finish building",
]
EXCUSE_CLOSERS = [
    "I'm sure you understand.", "This won't happen again (it will).",
    "Please accept this as a formal apology.", "Thank you for your compassion.",
    "I have attached a screenshot as proof (I have not).", "",
]


@app_commands.command(name="excuse", description="Generate an excuse for a late assignment 🎲")
@app_commands.describe(assignment="What's late, e.g. Networking lab report (optional)")
async def excuse_cmd(inter: discord.Interaction,
                     assignment: app_commands.Range[str, 1, 100] | None = None) -> None:
    what = f" for **{assignment.strip()}**" if assignment else ""
    text = " ".join(x for x in (random.choice(EXCUSE_OPENERS),
                                random.choice(EXCUSES) + ".",
                                random.choice(EXCUSE_CLOSERS)) if x)
    e = discord.Embed(title=f"🎲 Official excuse{what}", description=f"*\"{text}\"*",
                      colour=discord.Colour.teal())
    e.set_footer(text=f"Generated for {inter.user.display_name} · results not guaranteed")
    await inter.response.send_message(embed=e)


@tree.error
async def on_command_error(inter: discord.Interaction,
                           error: app_commands.AppCommandError) -> None:
    # Without this, a failing command just shows "The application did not
    # respond" in Discord with no explanation.
    if isinstance(error, app_commands.CommandOnCooldown):
        msg = f"⏳ Slow down! Try again in {error.retry_after:.0f}s."
    else:
        log.exception("Command failed", exc_info=error)
        msg = "❌ Something went wrong. It's been logged for the host."
    try:
        if inter.response.is_done():
            await inter.followup.send(msg, ephemeral=True)
        else:
            await inter.response.send_message(msg, ephemeral=True)
    except discord.DiscordException:
        pass


@client.event
async def on_ready() -> None:
    log.info("Logged in as %s", client.user)


if __name__ == "__main__":
    client.run(TOKEN, log_handler=None)
