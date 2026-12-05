"""Le Cyber Sec deadline bot.

Reads deadlines from a Moodle calendar link, posts a reminder in Discord
before each one is due, and lets people add their own with /deadline add.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

from deadlines import (Deadline, Store, due_reminders, find_moved,
                       parse_due, parse_moodle_ical, prune)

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
STORE = Store(Path(os.environ.get("DATA_FILE", "data.json")))

LIST_LIMIT = 15
EMBED_LIMIT = 4000  # Discord caps embed descriptions at 4096 characters


class DeadlineBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self) -> None:
        # Runs once per start. on_ready also fires after every reconnect, and
        # re-syncing commands each time wastes requests and can hit rate limits.
        self.tree.add_command(deadline)
        synced = await self.tree.sync()
        log.info("%d commands synced", len(synced))
        check_loop.start()


client = DeadlineBot()
tree = client.tree

moodle_cache: list[Deadline] = []
last_fetch: datetime | None = None
last_error: str | None = None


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
    return moodle_cache + STORE.manual_deadlines()


def upcoming() -> list[Deadline]:
    now = datetime.now(TZ)
    return sorted((d for d in all_deadlines() if d.due > now), key=lambda d: d.due)


def short_id(d: Deadline) -> int:
    return int(d.uid.split(":")[1])


def describe(d: Deadline) -> str:
    course = f" · {d.course}" if d.course else ""
    tag = f" ✍️ `#{short_id(d)}`" if d.source == "manual" else ""
    return f"**{d.title}**{tag}{course}\nDue <t:{d.unix}:F> (<t:{d.unix}:R>)"


def reminder_embed(d: Deadline, days: int) -> discord.Embed:
    left = d.due - datetime.now(TZ)
    if left <= timedelta(days=1):
        head = "⚠️ Due within 24 hours!"
        colour = discord.Colour.red()
    elif days >= 7:
        head = "⏰ Due in about a week"
        colour = discord.Colour.gold()
    else:
        head = f"⏰ Due in {left.days + 1} days"
        colour = discord.Colour.orange()
    e = discord.Embed(title=head, description=describe(d), colour=colour)
    if d.source == "manual":
        e.set_footer(text="Added with /deadline add")
    else:
        e.set_footer(text="From Moodle")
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
    """The person who added it, or anyone who can manage messages."""
    owner = entry.get("added_by_id")
    if owner is None or owner == user.id:  # entries from before this was tracked
        return True
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and perms.manage_messages)


# --------------------------------------------------------------- main loop

async def run_check() -> None:
    now = datetime.now(TZ)
    if last_fetch is None or now - last_fetch >= timedelta(hours=CHECK_HOURS):
        await fetch_moodle()

    deadlines = all_deadlines()
    moved = find_moved(deadlines, STORE, now)
    reminders = due_reminders(deadlines, STORE, now, REMINDER_DAYS)
    prune(STORE, now)
    STORE.save()  # also the heartbeat the Docker healthcheck watches

    if not (moved or reminders):
        return
    ch = await get_channel()
    if ch is None:
        return
    for d, old in moved:
        await ch.send(embed=discord.Embed(
            title="📅 Deadline moved",
            description=f"{describe(d)}\nWas: <t:{int(old.timestamp())}:F>",
            colour=discord.Colour.blue()))
    for d, days in reminders:
        await ch.send(embed=reminder_embed(d, days))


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


# ------------------------------------------------------------ slash commands

deadline = app_commands.Group(name="deadline", description="College deadlines")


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
            f"❌ Only {entry.get('added_by', 'the person who added it')} or a "
            "moderator can remove that one.", ephemeral=True)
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
    await run_check()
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
        "before each one, and when a due date moves.\n\n"
        "**/deadline list** – what's coming up (`private: True` shows only you)\n"
        "**/deadline add** – add something that isn't on Moodle. Pick the date "
        "from the suggestions, or type `12/12`, `tomorrow`, `fri`…\n"
        "**/deadline remove** – remove one you added (pick it from the list)\n"
        "**/deadline refresh** – check Moodle now"))
    await inter.response.send_message(embed=e, ephemeral=True)


@tree.error
async def on_command_error(inter: discord.Interaction,
                           error: app_commands.AppCommandError) -> None:
    # Without this, a failing command just shows "The application did not
    # respond" in Discord with no explanation.
    if isinstance(error, app_commands.CommandOnCooldown):
        msg = f"⏳ Moodle was just checked. Try again in {error.retry_after:.0f}s."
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
