"""Football tracker: Motor Lublin and Manchester United.

/motor, /united       next match (with countdown) and last result
/football table       this month's prediction league
/football setchannel  post match alerts in this channel (server owner)
/football setroast       who gets laughed at when United lose (server owner)
/football setmotorroast  who gets laughed at when Motor Lublin lose (server owner)

Alerts (in the football channel):
  - about 1 hour before kick-off
  - the final score once the match is finished
  - a "Predict the score" button on the 1-hour reminder (3 pts exact, 1 pt result)
  - a United win streak counter (celebrates 5 in a row) and a roast when United or Motor Lublin lose

Data comes from TheSportsDB's free API (no account needed). Set SPORTSDB_KEY
in the environment to use a different key.
Hooked into bot.py with:  import football  /  football.setup(client, STORE)
"""

from __future__ import annotations

import logging
import os
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import io

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

import standings
from deadlines import IRISH_TZ, irish_time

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

# United win streak + who gets laughed at when they lose (change with /football setroast)
STREAK_GOAL = 5
ROAST_DEFAULT = 344070950339346432  # Keeperview
LAUGHS = ["😂😂😂 HAHAHAHAHA", "🤣🤣🤣 LMAOOOO", "😂🫵 HAHA", "💀💀💀 NOT AGAIN"]
ROAST_LINES = [
    "how we feeling? 🤡",
    "animals of the grass? more like animals of the *bench* 🐑",
    "we are not nice... at football either 💀",
    "tell us again how this is the season 🤣",
    "it's ok, there's always next season. and the one after that. 🫠",
]
MOTOR_ROAST_LINES = [
    "engine stalled again? 🚗💨",
    "called Motor Lublin and still couldn't get out of first gear 💀",
    "check engine light has been on all season 🔧🤡",
    "relegation zone is looking mighty cosy 📉🤣",
    "even Manchester United wouldn't lose like that... okay maybe they would, still embarrassing 😭",
    "time to call a mechanic, this club is broken down on the hard shoulder 🛠️🫠",
]

# "Worst player" award after a loss or draw. Pure banter, no real ratings.
WORST_PLAYERS = [("Dalot", 3), ("Maguire", 3), ("Bruno Fernandes", 3), ("the goalkeeper", 1),
                 ("the manager", 1), ("the kit man", 0.3)]
MOTOR_WORST_PLAYERS = [("the entire back four", 3), ("the striker who forgot where the goal is", 3),
                       ("the midfielder hiding from the ball", 3), ("the goalkeeper", 2),
                       ("the manager", 1.5), ("the team bus driver", 0.5)]
WORST_REASONS = [
    "lost the ball more times than he touched it",
    "was spotted defending in the wrong postcode",
    "passed it to the other team like they were teammates",
    "jogged back like he was on a Sunday stroll",
    "complained to the ref for 90 minutes straight",
    "had a heat map that was one single dot",
    "made the opposition look like Real Madrid",
]

# Prediction league points
EXACT_PTS, RESULT_PTS = 3, 1

# Your own pictures: drop .png/.jpg/.gif/.webp files into these folders on GitHub.
#   images/loss/        one is posted with the roast when United lose
#   images/motor_loss/  one is posted with the roast when Motor Lublin lose
#   images/motor/       match artwork for /motor
#   images/united/      mixed in with the Animals of the grass banner on /united
IMAGES = Path(__file__).resolve().parent / "images"
PIC_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def pics(folder: str) -> list[Path]:
    d = IMAGES / folder
    return sorted(p for p in d.iterdir() if p.suffix.lower() in PIC_TYPES) if d.is_dir() else []


def pic_file(path: Path) -> discord.File:
    return discord.File(path, filename="pic" + path.suffix.lower())


_FB: "Football | None" = None  # set in setup(), used by the persistent predict button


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
    if style == "R":  # relative ("in 3 hours") is the same for everyone
        return f"<t:{int(dt.timestamp())}:R>"
    return irish_time(dt, style)  # absolute times are always Irish time


def worst_player(team: str = "united") -> str:
    pool = MOTOR_WORST_PLAYERS if team == "motor" else WORST_PLAYERS
    names, weights = zip(*pool)
    who = random.choices(names, weights=weights)[0]
    rating = random.choice([1.8, 2.4, 2.9, 3.1, 3.3, 3.6, 3.9])
    return f"🗑️ **Worst player:** {who} — **{rating}/10**, {random.choice(WORST_REASONS)}."


def streak_bar(n: int) -> str:
    return "🔥" * min(n, STREAK_GOAL) + "⬜" * max(0, STREAK_GOAL - n) + (f" (+{n - STREAK_GOAL})" if n > STREAK_GOAL else "")


class PredictModal(discord.ui.Modal):
    def __init__(self, eid: str, ev: dict):
        super().__init__(title="🔮 Predict the score")
        self.eid = eid
        self.home = discord.ui.TextInput(label=ev["home"][:45], placeholder="0", max_length=2)
        self.away = discord.ui.TextInput(label=ev["away"][:45], placeholder="0", max_length=2)
        self.add_item(self.home)
        self.add_item(self.away)

    async def on_submit(self, inter: discord.Interaction) -> None:
        fb = _FB
        try:
            h, a = int(str(self.home.value).strip()), int(str(self.away.value).strip())
            if not (0 <= h <= 20 and 0 <= a <= 20):
                raise ValueError
        except ValueError:
            await inter.response.send_message("❌ Use numbers like 2 and 1.", ephemeral=True)
            return
        w = fb.d["watch"].get(self.eid)
        if not w or fb.now() >= kickoff(w["ev"]):
            await inter.response.send_message("🔒 Too late, the match has kicked off.", ephemeral=True)
            return
        fb.d["preds"].setdefault(self.eid, {})[str(inter.user.id)] = [h, a]
        fb.store.save()
        ev = w["ev"]
        await inter.response.send_message(
            f"🔮 Locked in: **{ev['home']} {h}–{a} {ev['away']}**. You can change it until kick-off.",
            ephemeral=True)


class PredictButton(discord.ui.DynamicItem[discord.ui.Button], template=r"fbpred:(?P<eid>[0-9]+)"):
    def __init__(self, eid: str):
        super().__init__(discord.ui.Button(label="Predict the score", emoji="🔮",
                                           style=discord.ButtonStyle.primary,
                                           custom_id=f"fbpred:{eid}"))
        self.eid = eid

    @classmethod
    async def from_custom_id(cls, inter: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str], /):
        return cls(match["eid"])

    async def callback(self, inter: discord.Interaction) -> None:
        fb = _FB
        w = fb.d["watch"].get(self.eid) if fb else None
        if not w or fb.now() >= kickoff(w["ev"]):
            await inter.response.send_message("🔒 Predictions are closed for this match.", ephemeral=True)
            return
        await inter.response.send_modal(PredictModal(self.eid, w["ev"]))


# ------------------------------------------------------------------ tracker

class Football:
    def __init__(self, client: discord.Client, store):
        self.client, self.store = client, store
        self.banner: bytes | None = None
        self.d = store.data.setdefault("football", {})
        for k, v in {"channel": None, "cache": {}, "watch": {}, "sent": {}, "preds": {},
                     "table": {}, "streak": 0, "roast": ROAST_DEFAULT, "motor_roast": None}.items():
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
                    view = discord.ui.View(timeout=None)
                    view.add_item(PredictButton(eid))
                    await ch.send(embed=self.hour_embed(team, ev), view=view)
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
                    await self.full_time(ch, team, cur)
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

    def score_predictions(self, ev: dict) -> list[str]:
        preds = self.d["preds"].pop(ev["id"], {})
        if not preds:
            return []
        ko = kickoff(ev) or self.now()
        month = self.d["table"].setdefault(ko.astimezone(IRISH_TZ).strftime("%Y-%m"), {})
        real = (ev["hs"] > ev["as"]) - (ev["hs"] < ev["as"])
        exact, right, wrong = [], [], []
        for uid, (h, a) in preds.items():
            if [h, a] == [ev["hs"], ev["as"]]:
                pts, bucket = EXACT_PTS, exact
            elif (h > a) - (h < a) == real:
                pts, bucket = RESULT_PTS, right
            else:
                pts, bucket = 0, wrong
            month[uid] = month.get(uid, 0) + pts
            bucket.append(f"<@{uid}> ({h}–{a})")
        lines = []
        if exact:
            lines.append(f"🎯 **Exact score (+{EXACT_PTS}):** " + ", ".join(exact))
        if right:
            lines.append(f"👍 **Right result (+{RESULT_PTS}):** " + ", ".join(right))
        if wrong:
            lines.append("🤡 **Way off:** " + ", ".join(wrong))
        return lines

    async def full_time(self, ch, team: str, ev: dict) -> None:
        r = result_for(team, ev) or "D"
        embed = self.ft_embed(team, ev)
        file = None
        roast = None
        if team == "motor" and r != "W":
            embed.add_field(name="\u200b", value=worst_player("motor"), inline=False)
            if r == "L":
                who = f"<@{self.d['motor_roast']}>" if self.d.get("motor_roast") else "Motor Lublin fans"
                roast = (f"{random.choice(LAUGHS)}\nMotor Lublin lost **{ev['hs']}–{ev['as']}**"
                         f"\n{who} {random.choice(MOTOR_ROAST_LINES)}")
        if team == "united":
            before = self.d["streak"]
            if r == "W":
                self.d["streak"] = before + 1
                n = self.d["streak"]
                if n == STREAK_GOAL:
                    embed.add_field(name="🔥 FIVE IN A ROW 🔥",
                                    value=f"{streak_bar(n)}\nAnimals of the grass. We are not nice.",
                                    inline=False)
                    try:
                        from banner import united_banner
                        file = discord.File(io.BytesIO(united_banner()), filename="animals_of_the_grass.png")
                        embed.set_image(url="attachment://animals_of_the_grass.png")
                    except Exception:
                        log.exception("Couldn't draw the United banner")
                else:
                    embed.add_field(name="🔥 Win streak", value=f"{streak_bar(n)}  {n}/{STREAK_GOAL}",
                                    inline=False)
            else:
                self.d["streak"] = 0
                embed.add_field(name="\u200b", value=worst_player("united"), inline=False)
                if before:
                    embed.add_field(name="🔥 Win streak", value=f"Dead at {before}. ⬜⬜⬜⬜⬜", inline=False)
                if r == "L":
                    who = f"<@{self.d['roast']}>" if self.d.get("roast") else "United fans"
                    roast = (f"{random.choice(LAUGHS)}\nUnited lost **{ev['hs']}–{ev['as']}**"
                             + (f" and the {before}-game win streak is gone" if before else "")
                             + f"\n{who} {random.choice(ROAST_LINES)}")
        lines = self.score_predictions(ev)
        if lines:
            embed.add_field(name="🔮 Predictions", value="\n".join(lines)[:1024], inline=False)
        if ch is None:
            return
        if file:
            await ch.send(embed=embed, file=file)
        else:
            await ch.send(embed=embed)
        if roast:
            loss_pics = pics("loss" if team == "united" else "motor_loss")
            extra = {"file": pic_file(random.choice(loss_pics))} if loss_pics else {}
            await ch.send(roast, allowed_mentions=discord.AllowedMentions(users=True), **extra)

    def table_embed(self) -> discord.Embed:
        month = self.now().astimezone(IRISH_TZ).strftime("%Y-%m")
        rows = sorted(self.d["table"].get(month, {}).items(), key=lambda kv: -kv[1])
        medals = ["🥇", "🥈", "🥉"]
        text = "\n".join(f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{uid}> — **{pts}** pts"
                         for i, (uid, pts) in enumerate(rows[:15])) or "No predictions scored yet this month."
        e = discord.Embed(title=f"🔮 Prediction league · {self.now():%B}", description=text,
                          colour=discord.Colour.blurple())
        e.set_footer(text=f"Exact score {EXACT_PTS} pts · right result {RESULT_PTS} pt · "
                          "predict from the 1-hour reminder until kick-off")
        return e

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
        if team == "united":
            n = self.d.get("streak", 0)
            e.add_field(name="🔥 Win streak", value=f"{streak_bar(n)}  {n}/{STREAK_GOAL}", inline=False)
        e.set_footer(text="Alerts 1h before kick-off and at full time · data: TheSportsDB")
        return e


# ------------------------------------------------------------------ wiring

def setup(client: discord.Client, store) -> Football:
    global _FB
    fb = _FB = Football(client, store)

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
        if not inter.app_permissions.attach_files:
            await inter.followup.send(embed=embed)
            return
        choices: list[Path | None] = list(pics(team))
        if team == "united":
            choices.insert(0, None)  # Keep the generated banner in United's rotation.
        pick = random.choice(choices) if choices else None
        if pick is not None:
            f = pic_file(pick)
            embed.set_image(url=f"attachment://{f.filename}")
            await inter.followup.send(embed=embed, file=f)
            return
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

    @group.command(name="table", description="This month's prediction league")
    async def table_cmd(inter: discord.Interaction) -> None:
        await inter.response.send_message(embed=fb.table_embed(),
                                          allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="setroast", description="Who gets laughed at when United lose (owner only)")
    @app_commands.describe(user="The United fan to roast")
    async def setroast_cmd(inter: discord.Interaction, user: discord.User) -> None:
        if inter.guild is None or inter.user.id != inter.guild.owner_id:
            await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
            return
        fb.d["roast"] = user.id
        fb.store.save()
        await inter.response.send_message(f"😈 {user.mention} will now be roasted every time United lose.",
                                          allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="setmotorroast", description="Who gets laughed at when Motor Lublin lose (owner only)")
    @app_commands.describe(user="The Motor Lublin fan to roast")
    async def setmotorroast_cmd(inter: discord.Interaction, user: discord.User) -> None:
        if inter.guild is None or inter.user.id != inter.guild.owner_id:
            await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
            return
        fb.d["motor_roast"] = user.id
        fb.store.save()
        await inter.response.send_message(f"😈 {user.mention} will now be roasted every time Motor Lublin lose.",
                                          allowed_mentions=discord.AllowedMentions.none())

    client.add_dynamic_items(PredictButton)
    client.tree.add_command(motor_cmd)
    client.tree.add_command(united_cmd)
    client.tree.add_command(group)
    standings.setup(client, TEAMS)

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
