"""Current league standings, separate from the Discord prediction leaderboard."""
from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("deadline-bot.standings")
LEAGUES = {"united": ("Premier League", 20), "motor": ("Ekstraklasa", 18)}
HEADERS = ("Pos", "Team", "Pld", "W", "D", "L", "GF", "GA", "GD", "Pts")
AGENT = "DeadlineBot/1.0 (https://github.com/DISCORD-Bots-CNSM/deadline-bot)"


def season(now):
    start = now.year if now.month >= 7 else now.year - 1
    return f"{start}–{(start + 1) % 100:02d}"


class TableParser(HTMLParser):
    """Read the standings columns only. Ignore footnotes and qualification cells."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.active = self.skip = False
        self.row = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "sup":
            self.skip = True

    def handle_data(self, data):
        if self.cell is not None and not self.skip:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "sup":
            self.skip = False
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "table":
            self.active = False
        elif tag == "tr" and len(self.row) >= 10:
            if all(value.startswith(key) for value, key in zip(self.row, HEADERS)):
                self.active = True
            elif self.active and self.row[0].isdigit():
                self.rows.append(self.row[:10])


def parse(page, count):
    parser = TableParser()
    parser.feed(page)
    parser.close()
    rows = []
    for cells in parser.rows:
        rank, name, *stats = cells
        name = re.sub(r"\s*\([A-Z, ]+\)$", "", name)
        p, w, d, loss, gf, ga, gd, pts = (int(s.replace("−", "-")) for s in stats)
        if not name or int(rank) != len(rows) + 1 or p != w + d + loss or gd != gf - ga:
            raise ValueError("Invalid standings row")
        rows.append((int(rank), name, p, w, d, loss, gf, ga, gd, pts))
    if len(rows) != count:
        raise ValueError("Incomplete standings")
    return rows


def render(title, year, rows, team):
    image = Image.new("RGB", (1100, 164 + 54 * len(rows)), "#0d1726")
    draw = ImageDraw.Draw(image)
    regular = ImageFont.truetype("DejaVuSans.ttf", 27)
    bold = ImageFont.truetype("DejaVuSans-Bold.ttf", 27)
    heading = ImageFont.truetype("DejaVuSans-Bold.ttf", 42)
    small = ImageFont.truetype("DejaVuSans-Bold.ttf", 22)
    accent = f"#{team['colour']:06x}"
    draw.rectangle((0, 0, 1099, 7), fill=accent)
    draw.text((30, 52), title, font=heading, fill="white", anchor="lm")
    draw.text((1066, 52), year, font=bold, fill="#b5cbe0", anchor="rm")
    xs = (49, 100, 501, 574, 645, 716, 787, 858, 943, 1040)
    for i, row in enumerate([HEADERS, *rows]):
        y = 116 + 54 * i
        focus = row[1] == team["name"]
        bg = accent if focus else ("#1b2b40" if i % 2 else "#132135")
        draw.rectangle((12, y - 26, 1087, y + 26), fill=bg)
        for j, (x, value) in enumerate(zip(xs, row)):
            font = small if not i else bold if focus or j == 9 else regular
            colour = "#b5cbe0" if not i else "white"
            if focus and team["colour"] == 0xFFD200:
                colour = "#101827"
            label = str(value)
            if j == 1 and font.getlength(label) > 360:
                font = font.font_variant(size=max(14, int(font.size * 360 / font.getlength(label))))
            draw.text((x, y), label, font=font, anchor="lm" if j == 1 else "mm", fill=colour)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


async def fetch(url, count):
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": AGENT}) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            return await asyncio.to_thread(parse, await response.text(), count)


def setup(client, teams):
    cache = {}
    locks = {key: asyncio.Lock() for key in LEAGUES}
    retry = {}

    async def show(inter, key):
        await inter.response.defer()
        title, count = LEAGUES[key]
        team = teams[key]
        year = season(datetime.now(timezone.utc))
        url = "https://en.wikipedia.org/wiki/" + quote(year + "_" + title.replace(" ", "_"))
        async with locks[key]:
            entry = cache.get(key)
            if entry and (entry[0] != year or time.monotonic() - entry[1] >= 86400):
                entry = None
            if (not entry or time.monotonic() - entry[1] >= 1800) and time.monotonic() >= retry.get(key, 0):
                try:
                    rows = await fetch(url, count)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
                    log.warning("%s standings unavailable (%s)", title, type(err).__name__)
                    retry[key] = time.monotonic() + 60
                else:
                    try:
                        png = await asyncio.to_thread(render, title, year, rows, team)
                    except OSError:
                        png = None  # Plain Python installs may lack DejaVu.
                    cache[key] = entry = (year, time.monotonic(), rows, png)

        if entry is None:
            await inter.followup.send(f"Couldn't load the full {title} table. [View standings]({url}#League_table)")
            return
        _, fetched, rows, png = entry
        focus = next((r for r in rows if r[1] == team["name"]), None)
        summary = f"**{focus[1]}** · #{focus[0]} · {focus[-1]} pts" if focus else ""
        age = int((time.monotonic() - fetched) / 60)
        if age >= 30:
            summary += f"\nRefresh failed · showing a copy fetched {age} min ago."
        embed = discord.Embed(title=f"{title} · {year}", url=url + "#League_table",
                              description=summary, colour=team["colour"])
        embed.set_footer(text="Source: Wikipedia · Checked every 30 minutes on request")
        if png and inter.app_permissions.attach_files and inter.app_permissions.embed_links:
            file = discord.File(io.BytesIO(png), filename="standings.png", description=summary)
            embed.set_image(url="attachment://standings.png")
            await inter.followup.send(embed=embed, file=file)
        else:
            marker = "🔴" if key == "united" else "🟡"
            lines = [f"{r[0]}. {discord.utils.escape_markdown(r[1])} · {r[2]} played · {r[8]:+} GD · {r[9]} pts"
                     for r in rows]
            if focus:
                lines[focus[0] - 1] = f"{marker} **{lines[focus[0] - 1]}**"
            await inter.followup.send(f"**{title} · {year}**\n{summary}\n" + "\n".join(lines)
                                      + f"\nSource: <{url}>", allowed_mentions=discord.AllowedMentions.none())

    @client.tree.command(name="premierleague", description="Premier League table with Manchester United in red 🔴")
    async def premierleague(interaction: discord.Interaction):
        await show(interaction, "united")

    @client.tree.command(name="ekstraklasa", description="Ekstraklasa table with Motor Lublin in yellow 🟡")
    async def ekstraklasa(interaction: discord.Interaction):
        await show(interaction, "motor")
