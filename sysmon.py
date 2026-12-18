"""Server status: /server, /uptime and alerts when the NAS is in trouble.

Hooked into bot.py with two lines:  import sysmon  /  sysmon.setup(client, STORE)

What it can see from inside the container:
  * CPU, RAM and the host's uptime (psutil reads the host's /proc).
  * Free space on the bot's data folder (the dataset it is mounted from).

Also has /speedtest (download and upload speed only).

Optional TrueNAS API (set TRUENAS_URL and TRUENAS_API_KEY in .env) adds:
  * Pool health (ONLINE / DEGRADED ...).
  * TrueNAS's own active alerts, which already cover hot drives, failing
    SMART tests, degraded pools and so on.

It never touches the Docker socket, so it can't see or restart other
containers. Alerts are posted in the channel chosen with /serveralerts.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import random
import time
from datetime import datetime, timezone

import aiohttp
import discord
import psutil
from discord import app_commands
from discord.ext import tasks

log = logging.getLogger("deadline-bot.sysmon")

CHECK_MINUTES = 5
DISK_ALERT_PCT = float(os.environ.get("DISK_ALERT_PCT", "90"))
MEM_ALERT_PCT = float(os.environ.get("MEM_ALERT_PCT", "95"))
COOKED_CPU_PCT = 85.0
COOKED_LOAD_PER_CORE = 1.5
DATA_PATH = os.environ.get("SYSMON_DISK_PATH", "/data")
ALERT_LEVELS = {"WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
MAX_ALERT_TEXT = 300

SPEED_DOWN_URL = "https://speed.cloudflare.com/__down?bytes={n}"
SPEED_UP_URL = "https://speed.cloudflare.com/__up"
SPEED_STREAMS = 4
SPEED_DOWN_BYTES = 25_000_000     # per stream
SPEED_UP_BYTES = 8_000_000        # per stream
SPEED_PHASE_TIMEOUT = 20          # seconds, per direction

_STARTED = time.monotonic()


# ---------------------------------------------------------------- formatting
def fmt_duration(seconds: float) -> str:
    """4000000 -> '46d 7h', 3700 -> '1h 1m', 20 -> '20s'."""
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def bar(pct: float, width: int = 10) -> str:
    filled = round(max(0.0, min(100.0, pct)) / 100 * width)
    return "█" * filled + "░" * (width - filled)


def mbps(nbytes: int, seconds: float) -> float:
    """Bytes moved in `seconds` -> megabits per second."""
    return nbytes * 8 / seconds / 1_000_000 if seconds > 0 else 0.0


def is_cooked(snap: dict) -> bool:
    return (snap["cpu"] >= COOKED_CPU_PCT
            or snap["load_per_core"] >= COOKED_LOAD_PER_CORE)


# ----------------------------------------------------------------- snapshot
def local_snapshot() -> dict:
    """CPU / RAM / disk / uptime. Blocking (samples CPU), so run in a thread."""
    cpu = psutil.cpu_percent(interval=0.5)
    cores = psutil.cpu_count() or 1
    load1 = psutil.getloadavg()[0]
    mem = psutil.virtual_memory()
    try:
        disk = shutil.disk_usage(DATA_PATH)
        disk_total, disk_used = disk.total, disk.used
    except OSError:
        disk_total = disk_used = 0
    return {
        "cpu": cpu,
        "cores": cores,
        "load1": load1,
        "load_per_core": load1 / cores,
        "mem_pct": mem.percent,
        "mem_used": mem.total - mem.available,
        "mem_total": mem.total,
        "disk_pct": (disk_used / disk_total * 100) if disk_total else 0.0,
        "disk_used": disk_used,
        "disk_total": disk_total,
        "boot": psutil.boot_time(),
        "pools": [],
        "alerts": [],
        "truenas": None,        # None = not configured, "ok", or an error string
    }


class TrueNAS:
    """Tiny read-only client for the TrueNAS REST API."""

    def __init__(self) -> None:
        self.url = os.environ.get("TRUENAS_URL", "").strip().rstrip("/")
        self.key = os.environ.get("TRUENAS_API_KEY", "").strip()
        # Self-signed certificates are normal on a NAS, but verification
        # stays on unless you explicitly turn it off.
        self.verify = os.environ.get("TRUENAS_VERIFY_TLS", "true").lower() != "false"

    @property
    def configured(self) -> bool:
        return bool(self.url and self.key)

    async def _get(self, session: aiohttp.ClientSession, path: str):
        async with session.get(f"{self.url}/api/v2.0/{path}") as resp:
            resp.raise_for_status()
            return await resp.json()

    async def fill(self, snap: dict) -> None:
        if not self.configured:
            return
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            connector = aiohttp.TCPConnector(ssl=None if self.verify else False)
            headers = {"Authorization": f"Bearer {self.key}"}
            async with aiohttp.ClientSession(
                    timeout=timeout, connector=connector, headers=headers) as session:
                pools = await self._get(session, "pool")
                alerts = await self._get(session, "alert/list")
            snap["pools"] = [
                {"name": p.get("name", "?"), "status": p.get("status", "?"),
                 "healthy": bool(p.get("healthy"))}
                for p in pools]
            snap["alerts"] = [
                {"key": f"tn:{a.get('uuid') or a.get('klass')}",
                 "level": a.get("level", ""),
                 "text": str(a.get("formatted") or a.get("klass") or "alert")}
                for a in alerts
                if not a.get("dismissed") and a.get("level") in ALERT_LEVELS]
            snap["truenas"] = "ok"
        except Exception as exc:  # network, TLS, auth, bad JSON ...
            log.warning("TrueNAS API check failed: %s", exc)
            snap["truenas"] = type(exc).__name__


async def take_snapshot(truenas: TrueNAS) -> dict:
    snap = await asyncio.to_thread(local_snapshot)
    await truenas.fill(snap)
    return snap


# --------------------------------------------------------------- speed test
async def _run_streams(make_coro) -> tuple[int, float]:
    """Run SPEED_STREAMS transfers at once; returns (bytes moved, seconds)."""
    started = time.monotonic()
    results = await asyncio.wait_for(
        asyncio.gather(*(make_coro() for _ in range(SPEED_STREAMS))),
        timeout=SPEED_PHASE_TIMEOUT)
    return sum(results), time.monotonic() - started


async def run_speedtest() -> tuple[float, float]:
    """(download Mbps, upload Mbps) measured against Cloudflare's test files.
    Only the two speeds are returned: nothing about the network is kept."""
    timeout = aiohttp.ClientTimeout(total=SPEED_PHASE_TIMEOUT + 5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async def down() -> int:
            total = 0
            url = SPEED_DOWN_URL.format(n=SPEED_DOWN_BYTES)
            async with session.get(url) as resp:
                resp.raise_for_status()
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    total += len(chunk)
            return total

        payload = bytes(SPEED_UP_BYTES)

        async def up() -> int:
            async with session.post(SPEED_UP_URL, data=payload) as resp:
                resp.raise_for_status()
                await resp.read()
            return len(payload)

        down_bytes, down_secs = await _run_streams(down)
        up_bytes, up_secs = await _run_streams(up)
    return mbps(down_bytes, down_secs), mbps(up_bytes, up_secs)


# ------------------------------------------------------------------- alerts
def find_problems(snap: dict) -> dict[str, str]:
    """Current problems as {stable key: message}."""
    out: dict[str, str] = {}
    if snap["disk_total"] and snap["disk_pct"] >= DISK_ALERT_PCT:
        out["disk"] = (f"💾 Disk is {snap['disk_pct']:.0f}% full "
                       f"({fmt_bytes(snap['disk_used'])} of {fmt_bytes(snap['disk_total'])})")
    if snap["mem_pct"] >= MEM_ALERT_PCT:
        out["mem"] = f"🧠 RAM is {snap['mem_pct']:.0f}% used"
    for pool in snap["pools"]:
        if not pool["healthy"] or pool["status"] != "ONLINE":
            out[f"pool:{pool['name']}"] = (
                f"🛑 Pool **{pool['name']}** is {pool['status']}"
                + ("" if pool["healthy"] else " (unhealthy)"))
    for alert in snap["alerts"]:
        text = alert["text"]
        if len(text) > MAX_ALERT_TEXT:
            text = text[:MAX_ALERT_TEXT - 1] + "…"
        out[alert["key"]] = f"⚠️ TrueNAS {alert['level'].lower()}: {text}"
    if snap["truenas"] not in (None, "ok"):
        out["truenas"] = f"🔌 Can't reach the TrueNAS API ({snap['truenas']})"
    return out


def diff_problems(active: dict, current: dict) -> tuple[list[str], list[str]]:
    """(new problem messages, resolved messages). `active` is what was
    already reported earlier, as {key: message}."""
    new = [msg for key, msg in current.items() if key not in active]
    resolved = [msg for key, msg in active.items() if key not in current]
    return new, resolved


# ------------------------------------------------------------------ embeds
def status_embed(snap: dict) -> discord.Embed:
    cooked = is_cooked(snap)
    embed = discord.Embed(
        title="🖥️ Server status",
        description="🔥 **The NAS is cooked.**" if cooked else "😎 NAS is chilling.",
        colour=discord.Colour.red() if cooked else discord.Colour.green(),
        timestamp=datetime.now(timezone.utc))
    embed.add_field(
        name="CPU",
        value=f"`{bar(snap['cpu'])}` {snap['cpu']:.0f}%\n"
              f"load {snap['load1']:.2f} on {snap['cores']} cores")
    embed.add_field(
        name="RAM",
        value=f"`{bar(snap['mem_pct'])}` {snap['mem_pct']:.0f}%\n"
              f"{fmt_bytes(snap['mem_used'])} of {fmt_bytes(snap['mem_total'])}")
    if snap["disk_total"]:
        embed.add_field(
            name="Bot storage",
            value=f"`{bar(snap['disk_pct'])}` {snap['disk_pct']:.0f}%\n"
                  f"{fmt_bytes(snap['disk_used'])} of {fmt_bytes(snap['disk_total'])}")
    embed.add_field(name="NAS uptime",
                    value=fmt_duration(time.time() - snap["boot"]))
    if snap["truenas"] == "ok":
        if snap["pools"]:
            lines = [f"{'✅' if p['healthy'] and p['status'] == 'ONLINE' else '🛑'} "
                     f"**{p['name']}**: {p['status']}" for p in snap["pools"]]
        else:
            lines = ["No pools found"]
        embed.add_field(name="Pools", value="\n".join(lines), inline=False)
        embed.add_field(name="TrueNAS alerts",
                        value=(f"⚠️ {len(snap['alerts'])} active"
                               if snap["alerts"] else "✅ None"))
    elif snap["truenas"]:
        embed.add_field(name="Pools", value=f"🔌 TrueNAS API unreachable "
                                            f"({snap['truenas']})", inline=False)
    else:
        embed.set_footer(text="Set TRUENAS_URL and TRUENAS_API_KEY for pool health.")
    return embed


# -------------------------------------------------------------------- setup
CRUISING_LINES = [
    "✈️ Cruising at 35,000 ft. Please keep your seatbelt fastened.",
    "✈️ Captain speaking: smooth air, no turbulence expected.",
    "✈️ Tray tables up, uptime stable.",
]


def setup(client: discord.Client, store) -> None:
    state = store.data.setdefault("sysmon", {})
    state.setdefault("channel", None)
    state.setdefault("active", {})
    truenas = TrueNAS()

    @app_commands.command(name="server", description="How is the NAS doing? 🖥️")
    async def server_cmd(inter: discord.Interaction) -> None:
        await inter.response.defer()
        snap = await take_snapshot(truenas)
        await inter.followup.send(embed=status_embed(snap))

    @app_commands.command(name="uptime", description="How long the bot and the NAS have been up ⏱️")
    async def uptime_cmd(inter: discord.Interaction) -> None:
        bot_up = fmt_duration(time.monotonic() - _STARTED)
        nas_up = fmt_duration(time.time() - psutil.boot_time())
        await inter.response.send_message(
            f"⏱️ Bot: **{bot_up}** since the last restart\n"
            f"🖥️ NAS: **{nas_up}** since it booted\n"
            f"{random.choice(CRUISING_LINES)}")

    @app_commands.command(name="serveralerts",
                          description="Post NAS alerts in this channel, or turn them off (owner only)")
    @app_commands.choices(mode=[app_commands.Choice(name="on (this channel)", value="on"),
                                app_commands.Choice(name="off", value="off")])
    async def alerts_cmd(inter: discord.Interaction,
                         mode: app_commands.Choice[str]) -> None:
        if inter.guild is None or inter.user.id != inter.guild.owner_id:
            await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
            return
        if mode.value == "on":
            state["channel"] = inter.channel_id
            msg = "✅ NAS alerts will be posted here."
        else:
            state["channel"] = None
            msg = "🔕 NAS alerts are off."
        store.save()
        await inter.response.send_message(msg, ephemeral=True)

    client.tree.add_command(server_cmd)
    client.tree.add_command(uptime_cmd)
    client.tree.add_command(alerts_cmd)

    # One connection shared by all users and guilds. Read after load_dotenv().
    try:
        cooldown = int(os.getenv("SPEEDTEST_COOLDOWN_MINUTES", "10")) * 60
        if cooldown <= 0:
            raise ValueError
    except ValueError:
        log.warning("Invalid SPEEDTEST_COOLDOWN_MINUTES, using 10 minutes")
        cooldown = 600
    speed_lock = asyncio.Lock()
    next_test = 0.0
    last_result = None

    @app_commands.command(name="speedtest", description="Test the NAS's internet speed 🚀")
    async def speedtest_cmd(inter: discord.Interaction) -> None:
        nonlocal next_test, last_result
        if speed_lock.locked():
            await inter.response.send_message(
                "⏳ A speed test is already running.", ephemeral=True)
            return

        remaining = math.ceil(next_test - time.monotonic())
        if remaining > 0:
            minutes, seconds = divmod(remaining, 60)
            msg = f"⏳ Next speed test available in **{minutes}m {seconds:02d}s**."
            if last_result is not None:
                down, up = last_result
                msg += (f"\nLast result: ⬇️ **{down:.0f} Mbps** down, "
                        f"⬆️ **{up:.0f} Mbps** up.")
            await inter.response.send_message(msg, ephemeral=True)
            return

        # Acquire before the first await so simultaneous commands cannot queue.
        async with speed_lock:
            await inter.response.defer()
            try:
                last_result = await run_speedtest()
            except Exception as exc:
                last_result = None
                log.warning("Speed test failed: %s", exc)
            finally:
                # A failed test can still consume bandwidth.
                next_test = time.monotonic() + cooldown

        if last_result is None:
            await inter.followup.send(
                f"😵 The speed test failed. Try again in {cooldown // 60} min.")
            return
        down, up = last_result
        await inter.followup.send(
            f"🚀 **Speed test**\n⬇️ Download: **{down:.0f} Mbps**\n"
            f"⬆️ Upload: **{up:.0f} Mbps**")

    client.tree.add_command(speedtest_cmd)

    async def tick() -> None:
        snap = await take_snapshot(truenas)
        current = find_problems(snap)
        new, resolved = diff_problems(state["active"], current)
        if not new and not resolved:
            return
        # Remember what was reported even if no channel is set, so turning
        # alerts on later doesn't dump an old backlog.
        channel = client.get_channel(state["channel"]) if state["channel"] else None
        if channel is not None:
            lines = [f"🚨 {m}" for m in new]
            lines += [f"✅ Resolved: {m}" for m in resolved]
            await channel.send("\n".join(lines))
        state["active"] = current
        store.save()

    @tasks.loop(minutes=CHECK_MINUTES)
    async def loop() -> None:
        try:
            await tick()
        except Exception:
            log.exception("Server check failed; will retry")

    @loop.before_loop
    async def before() -> None:
        await client.wait_until_ready()

    loop.start()
