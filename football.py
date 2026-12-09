"""Football tracker: Motor Lublin and Manchester United.

/motor, /united       next match (with countdown) and last result
/football setchannel  post match alerts in this channel (server owner)

Alerts (in the football channel):
  - about 1 hour before kick-off
  - the final score once the match is finished

Data comes from TheSportsDB's free API (no account needed). Set SPORTSDB_KEY
in the environment to use a different key.
Hooked into bot.py with:  import football  /  football.setup(client, STORE)
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import io

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

log = logging.getLogger("deadline-bot.football")

API = f"https://www.thesportsdb.com/api/v1/json/{os.environ.get('SPORTSDB_KEY', '123')}/"

TEAMS = {
    "motor": {"id": "147435", "name": "Motor Lublin", "emoji": "🟡🔵", "colour": 0xFFD200},
    "united": {"id": "133612", "name": "Manchester United", "emoji": "🔴😈", "colour": 0xDA291C},
}

REFRESH_EVERY = timedelta(minutes=30)
HOUR_BEFORE = timedelta(minutes=65)      # loop runs every 5 min, so 60-65 min before
FT_CHECK_AFTER = timedelta(minutes=105)  # 90 min + half time + stoppage
GIVE_UP_AFTER = timedelta(hours=6)
FINISHED = {"FT", "AET", "PEN", "AP", "Match Finished", "After Extra Time", "After Penalties"}
CALLED_OFF = {"PST": "postponed", "CANC": "cancelled", "ABD": "abandoned",
              "Postponed": "postponed", "Cancelled": "cancelled", "Abandoned": "abandoned"}

QUIPS = {
    "motor": {"W": "YES! 🎉 Motor win!", "D": "NO. Manchester United better.",
              "L": "NO. Manchester United better."},
    "united": {"W": "GGMU 🔴", "D": "Meh. 😐", "L": "Pain. 💀"},
}
RESULT_EMOJI = {"W": "✅", "D": "🤝", "L": "❌"}


# ------------------------------------------------------------------ data

def parse_time(raw: dict) -> datetime | None:
    ts = raw.get("strTimestamp")
    if not ts and raw.get("dateEvent"):
        ts = f"{raw['dateEvent']}T{raw.get('strTime') or '12:00:00'}"
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # TheSportsDB uses UTC


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def event(raw: dict) -> dict:
    """Keep only what the bot needs, in a form that fits in the data file."""
    ko = parse_time(raw)
    return {
        "id": str(raw.get("idEvent")),
        "home": raw.get("strHomeTeam") or "?",
        "away": raw.get("strAwayTeam") or "?",
        "home_id": str(raw.get("idHomeTeam") or ""),
        "away_id": str(raw.get("idAwayTeam") or ""),
        "hs": _int(raw.get("intHomeScore")),
        "as": _int(raw.get("intAwayScore")),
        "status": raw.get("strStatus") or "",
        "league": raw.get("strLeague") or "",
        "round": raw.get("intRound") or "",
        "venue": raw.get("strVenue") or "",
        "ko": ko.isoformat() if ko else None,
    }


def kickoff(ev: dict) -> datetime | None:
    return datetime.fromisoformat(ev["ko"]) if ev.get("ko") else None


def result_for(team_key: str, ev: dict) -> str | None:
    """W / D / L from the tracked team's point of view."""
    if ev["hs"] is None or ev["as"] is None:
        return None
    mine, theirs = ev["hs"], ev["as"]
    if ev["away_id"] == TEAMS[team_key]["id"] or (
            not ev["away_id"] and ev["away"] == TEAMS[team_key]["name"]):
        mine, theirs = theirs, mine
    return "W" if mine > theirs else "D" if mine == theirs else "L"


def score_line(ev: dict) -> str:
    return f"**{ev['home']} {ev['hs']}–{ev['as']} {ev['away']}**"


def fixture_line(ev: dict) -> str:
    return f"**{ev['home']}** vs **{ev['away']}**"


def ts(dt: datetime, style: str) -> str:
    return f"<t:{int(dt.timestamp())}:{style}>"  # shows in each person's own timezone


# ------------------------------------------------------------------ tracker

class Football:
    def __init__(self, client: discord.Client, store):
        self.client, self.store = client, store
        self.banner: bytes | None = None
        self.d = store.data.setdefault("football", {})
        for k, v in {"channel": None, "cache": {}, "watch": {}, "sent": {}}.items():
            self.d.setdefault(k, v)

    @staticmethod
    def now() -> datetime:
        return datetime.now(timezone.utc)

    async def get(self, path: str) -> dict:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout,
                                         headers={"User-Agent": "deadline-bot"}) as s:
            async with s.get(API + path) as r:
                r.raise_for_status()
                return await r.json(content_type=None) or {}

    async def refresh(self, team_key: str, force: bool = False) -> dict:
        c = self.d["cache"].get(team_key, {})
        fetched = c.get("fetched")
        if not force and fetched and self.now() - datetime.fromisoformat(fetched) < REFRESH_EVERY:
            return c
        tid = TEAMS[team_key]["id"]
        nxt = (await self.get(f"eventsnext.php?id={tid}")).get("events") or []
        last = (await self.get(f"eventslast.php?id={tid}")).get("results") or []
        c = {"next": event(nxt[0]) if nxt else None,
             "last": event(last[0]) if last else None,
             "fetched": self.now().isoformat()}
        self.d["cache"][team_key] = c
        ev = c["next"]
        if ev and ev["ko"] and ev["id"] not in self.d["sent"]:
            self.d["watch"][ev["id"]] = {"team": team_key, "ev": ev}
        elif ev and ev["id"] in self.d["watch"]:
            self.d["watch"][ev["id"]]["ev"] = ev  # pick up kick-off time changes
        self.store.save()
        return c

    async def channel(self):
        cid = self.d["channel"]
        if cid:
            ch = self.client.get_channel(cid)
            if ch is None:
                try:
                    ch = await self.client.fetch_channel(cid)
                except discord.DiscordException:
                    ch = None
            if ch is not None:
                return ch
        # Fall back to a text channel with football / sport / match in its name
        for g in self.client.guilds:
            for ch in g.text_channels:
                if any(w in ch.name.lower() for w in ("football", "sport", "match", "soccer")):
                    self.d["channel"] = ch.id
                    self.store.save()
                    return ch
        return None

    def mark(self, event_id: str, what: str) -> None:
        self.d["sent"].setdefault(event_id, [])
        if what not in self.d["sent"][event_id]:
            self.d["sent"][event_id].append(what)
        # keep the data file small: forget old matches
        if len(self.d["sent"]) > 60:
            for k in list(self.d["sent"])[:-60]:
                del self.d["sent"][k]

    async def tick(self) -> None:
        for key in TEAMS:
            try:
                await self.refresh(key)
            except Exception:
                log.exception("Football refresh failed for %s", key)
        ch = await self.channel()
        now = self.now()
        for eid, w in list(self.d["watch"].items()):
            team, ev = w["team"], w["ev"]
            ko = kickoff(ev)
            sent = self.d["sent"].get(eid, [])
            if ko is None:
                continue
            # 1 hour before
            if "hour" not in sent and timedelta(0) < ko - now <= HOUR_BEFORE:
                if ch is not None:
                    await ch.send(embed=self.hour_embed(team, ev))
                self.mark(eid, "hour")
            elif "hour" not in sent and now >= ko:
                self.mark(eid, "hour")  # bot was down; don't send a late reminder
            # final whistle
            if now >= ko + FT_CHECK_AFTER:
                try:
                    found = (await self.get(f"lookupevent.php?id={eid}")).get("events") or []
                except Exception:
                    log.exception("Football lookup failed for %s", eid)
                    continue
                cur = event(found[0]) if found else ev
                if cur["status"] in FINISHED and cur["hs"] is not None:
                    if ch is not None:
                        await ch.send(embed=self.ft_embed(team, cur))
                    self.mark(eid, "ft")
                    self.d["watch"].pop(eid, None)
                    self.d["cache"].setdefault(team, {})["fetched"] = None  # refresh next tick
                elif cur["status"] in CALLED_OFF:
                    if ch is not None:
                        await ch.send(f"⚠️ {fixture_line(cur)} was **{CALLED_OFF[cur['status']]}**.")
                    self.mark(eid, "ft")
                    self.d["watch"].pop(eid, None)
                elif now >= ko + GIVE_UP_AFTER:
                    log.warning("No final score for %s after 6h, giving up", eid)
                    self.d["watch"].pop(eid, None)
                    self.mark(eid, "gaveup")
        self.store.save()

    # -------------------------------------------------------------- embeds

    def hour_embed(self, team: str, ev: dict) -> discord.Embed:
        t, ko = TEAMS[team], kickoff(ev)
        e = discord.Embed(title=f"⏰ {t['emoji']} Kick-off in 1 hour!",
                          description=f"{fixture_line(ev)}\nKick-off {ts(ko, 't')} ({ts(ko, 'R')})",
                          colour=t["colour"])
        meta = " · ".join(x for x in (f"🏆 {ev['league']}" if ev["league"] else "",
                                      f"🏟️ {ev['venue']}" if ev["venue"] else "") if x)
        if meta:
            e.add_field(name="​", value=meta, inline=False)
        return e

    def ft_embed(self, team: str, ev: dict) -> discord.Embed:
        t = TEAMS[team]
        r = result_for(team, ev) or "D"
        e = discord.Embed(title=f"🏁 Full time {t['emoji']}",
                          description=f"{RESULT_EMOJI[r]} {score_line(ev)}\n\n{QUIPS[team][r]}",
                          colour=t["colour"])
        if ev["league"]:
            e.set_footer(text=ev["league"])
        return e

    def team_embed(self, team: str, c: dict) -> discord.Embed:
        t = TEAMS[team]
        e = discord.Embed(title=f"{t['emoji']} {t['name']}", colour=t["colour"])
        nxt, last = c.get("next"), c.get("last")
        if nxt and kickoff(nxt):
            ko = kickoff(nxt)
            extra = " · ".join(x for x in (nxt["league"], nxt["venue"]) if x)
            e.add_field(name="📅 Next match",
                        value=f"{fixture_line(nxt)}\n{ts(ko, 'F')} ({ts(ko, 'R')})"
                              + (f"\n-# {extra}" if extra else ""),
                        inline=False)
        else:
            e.add_field(name="📅 Next match", value="No fixture found yet.", inline=False)
        if last and last["hs"] is not None:
            r = result_for(team, last) or "D"
            e.add_field(name="🏁 Last result",
                        value=f"{RESULT_EMOJI[r]} {score_line(last)}\n-# {last['league']}",
                        inline=False)
        e.set_footer(text="Alerts 1h before kick-off and at full time · data: TheSportsDB")
        return e


# ------------------------------------------------------------------ wiring

def setup(client: discord.Client, store) -> Football:
    fb = Football(client, store)

    async def show(inter: discord.Interaction, team: str) -> None:
        await inter.response.defer()
        try:
            c = await fb.refresh(team)
        except Exception:
            log.exception("Football refresh failed")
            c = fb.d["cache"].get(team)
            if not c:
                await inter.followup.send("⚠️ Couldn't reach the football data right now. Try again later.")
                return
        embed = fb.team_embed(team, c)
        if team == "united":
            if fb.banner is None:
                try:
                    from banner import united_banner
                    fb.banner = united_banner()
                except Exception:
                    log.exception("Couldn't draw the United banner")
                    fb.banner = b""
            if fb.banner:
                embed.set_image(url="attachment://animals_of_the_grass.png")
                await inter.followup.send(embed=embed, file=discord.File(
                    io.BytesIO(fb.banner), filename="animals_of_the_grass.png"))
                return
        await inter.followup.send(embed=embed)

    @app_commands.command(name="motor", description="Motor Lublin: next match and last result 🟡🔵")
    async def motor_cmd(inter: discord.Interaction) -> None:
        await show(inter, "motor")

    @app_commands.command(name="united", description="Manchester United: next match and last result 🔴")
    async def united_cmd(inter: discord.Interaction) -> None:
        await show(inter, "united")

    group = app_commands.Group(name="football", description="Football alerts ⚽")

    @group.command(name="setchannel", description="Post match alerts in this channel (owner only)")
    async def setchannel_cmd(inter: discord.Interaction) -> None:
        if inter.guild is None or inter.user.id != inter.guild.owner_id:
            await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
            return
        fb.d["channel"] = inter.channel_id
        fb.store.save()
        await inter.response.send_message(
            "✅ Match alerts for Motor Lublin and Manchester United will be posted here.",
            ephemeral=True)

    client.tree.add_command(motor_cmd)
    client.tree.add_command(united_cmd)
    client.tree.add_command(group)

    @tasks.loop(minutes=5)
    async def loop() -> None:
        try:
            await fb.tick()
        except Exception:
            log.exception("Football tick failed; will retry")

    @loop.before_loop
    async def before() -> None:
        await client.wait_until_ready()

    loop.start()
    return fb
