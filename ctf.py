"""CTF of the day.

Every morning the bot posts a small capture-the-flag puzzle (base64, ciphers,
hashes, ports, subnetting, layered encodings...). People answer privately
with /solve, the channel only sees who solved it, and points go on a monthly
leaderboard.

Challenges are generated from a seed that includes a server secret (the bot
token by default), so reading this code doesn't reveal the answers.

Hooked into bot.py with two lines:  import ctf  /  ctf.setup(client, STORE, TZ)
"""

from __future__ import annotations

import base64
import codecs
import hashlib
import logging
import os
import random
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import tasks

log = logging.getLogger("deadline-bot.ctf")

POST_AT = time(9, 0)
HINT_COST = 20
BASE_POINTS = {1: 100, 2: 150, 3: 200}
PLACE_BONUS = [50, 20, 10]          # 1st, 2nd, 3rd solver
STARS = {1: "⭐", 2: "⭐⭐", 3: "⭐⭐⭐"}
_SECRET = (os.environ.get("CTF_SECRET") or os.environ.get("DISCORD_TOKEN", "")).encode()

WORDS = [
    "firewall", "packet", "router", "subnet", "gateway", "kernel", "rootkit",
    "phishing", "payload", "exploit", "sandbox", "honeypot", "botnet",
    "cipher", "keylogger", "trojan", "malware", "backdoor", "netmask",
    "handshake", "checksum", "latency", "bandwidth", "protocol", "socket",
    "daemon", "sudo", "ethernet", "wireshark", "nmap", "proxy", "tunnel",
    "token", "session", "cookie", "hashcat", "bruteforce", "zeroday",
    "patch", "uptime", "loopback", "localhost", "broadcast", "multicast",
    "spoofing", "sniffer", "ransomware", "encryption", "decrypt", "vlan",
]
PORTS = {
    22: "ssh", 21: "ftp", 23: "telnet", 25: "smtp", 53: "dns", 80: "http",
    110: "pop3", 143: "imap", 443: "https", 3389: "rdp", 3306: "mysql",
    161: "snmp", 67: "dhcp", 69: "tftp", 445: "smb", 389: "ldap",
}
HASH_WORDS = ["password", "letmein", "admin", "dragon", "qwerty", "monkey",
              "football", "sunshine", "iloveyou", "trustno1", "shadow", "master"]


@dataclass
class Challenge:
    kind: str
    difficulty: int
    prompt: str          # Discord markdown shown to everyone
    answer: str          # normalised answer
    hint: str


# ----------------------------------------------------------------- helpers

def normalise(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"^(flag|ctf)\{(.*)\}$", r"\2", t)
    return re.sub(r"\s+", "", t)


def _caesar(s: str, k: int) -> str:
    return "".join(chr((ord(c) - 97 + k) % 26 + 97) if c.isalpha() else c
                   for c in s)


def _vigenere(s: str, key: str) -> str:
    out, i = [], 0
    for c in s:
        if c.isalpha():
            out.append(chr((ord(c) - 97 + ord(key[i % len(key)]) - 97) % 26 + 97))
            i += 1
        else:
            out.append(c)
    return "".join(out)


def _b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


# -------------------------------------------------------------- generators
# Each takes a seeded Random and returns a Challenge.

def g_base64(r):
    w = r.choice(WORDS)
    return Challenge("base64", 1, f"Decode this:\n```\n{_b64('flag{' + w + '}')}\n```",
                     w, "Those `=` signs at the end are a big clue. Base…?")


def g_hex(r):
    w = r.choice(WORDS)
    return Challenge("hex", 1, f"Decode this:\n```\n{('flag{' + w + '}').encode().hex()}\n```",
                     w, "Only 0-9 and a-f. Two characters per letter.")


def g_binary(r):
    w = r.choice([x for x in WORDS if len(x) <= 7])
    bits = " ".join(f"{b:08b}" for b in w.encode())
    return Challenge("binary", 1, f"Decode this:\n```\n{bits}\n```",
                     w, "8 bits per character. Think ASCII.")


def g_rot13(r):
    w = r.choice(WORDS)
    return Challenge("rot13", 1, f"Decode this:\n```\n{codecs.encode('flag ' + w, 'rot13')}\n```",
                     w, "Julius would be proud. Shift of 13.")


def g_caesar(r):
    w = r.choice(WORDS)
    k = r.randint(3, 23)
    return Challenge("caesar", 2,
                     f"A Caesar cipher with an **unknown shift**:\n```\n{_caesar('the flag is ' + w, k)}\n```",
                     w, "Try all 25 shifts. The first three words are a giveaway.")


def g_vigenere(r):
    w = r.choice(WORDS)
    key = r.choice(["tus", "cnsm", "moylish", "limerick", "linux", "cisco"])
    return Challenge("vigenere", 2,
                     f"Vigenère cipher. The key is something you see every day at college.\n```\n{_vigenere('flag ' + w, key)}\n```",
                     w, f"The key has {len(key)} letters.")


def g_port(r):
    port, svc = r.choice(sorted(PORTS.items()))
    return Challenge("port", 1,
                     f"Which protocol/service uses **port {port}** by default? (one word, e.g. `ssh`)",
                     svc, "Think back to your networking labs. Or /etc/services 👀")


def g_subnet(r):
    prefix = r.randint(22, 29)
    hosts = 2 ** (32 - prefix) - 2
    return Challenge("subnet", 2,
                     f"How many **usable host addresses** are in a **/{prefix}** subnet? (just the number)",
                     str(hosts), "2^(32 − prefix), minus network and broadcast.")


def g_hash(r):
    w = r.choice(HASH_WORDS)
    algo = r.choice(["md5", "sha1"])
    digest = hashlib.new(algo, w.encode()).hexdigest()
    return Challenge("hash", 2,
                     f"Someone used a terrible password. Crack this **{algo.upper()}** hash:\n```\n{digest}\n```",
                     w, "It's in every top-20 worst-passwords list. Rainbow tables exist…")


def g_layers(r):
    w = r.choice(WORDS)
    k = r.randint(3, 23)
    layered = _b64(_caesar("flag " + w, k).encode().hex())
    return Challenge("layers", 3,
                     f"Layer cake 🎂 Three encodings deep:\n```\n{layered}\n```",
                     w, "Outside in: base64 → hex → a Caesar shift.")


def g_xor(r):
    w = r.choice(WORDS)
    key = r.randint(1, 255)
    data = bytes(b ^ key for b in ("flag{" + w + "}").encode()).hex()
    return Challenge("xor", 3,
                     f"XOR'd with a **single-byte key**:\n```\n{data}\n```",
                     w, "The plaintext starts with `flag{`. XOR the first byte with `f` (0x66).")


def g_log(r):
    w = r.choice(WORDS)
    ips = [f"10.0.{r.randint(0, 9)}.{r.randint(2, 254)}" for _ in range(6)]
    lines = []
    for i, ip in enumerate(ips):
        lines.append(f"Dec 09 0{r.randint(1, 8)}:{r.randint(10, 59)}:{r.randint(10, 59)} "
                     f"sshd[{r.randint(1000, 9999)}]: Failed password for root from {ip}")
    hidden = f"Dec 09 03:14:15 sshd[1337]: Accepted password for admin from 10.0.6.66 ua={_b64(w)}"
    lines.insert(r.randint(1, len(lines)), hidden)
    return Challenge("log", 3,
                     "Something got in. Find the flag in this auth log:\n```\n" + "\n".join(lines) + "\n```",
                     w, "Only one login *succeeded*. What's that odd field at the end?")


GENERATORS = {1: [g_base64, g_hex, g_binary, g_rot13, g_port],
              2: [g_caesar, g_vigenere, g_subnet, g_hash],
              3: [g_layers, g_xor, g_log]}


def difficulty_for(day) -> int:
    # Mon/Tue easy, Wed/Thu medium, Fri hard, weekends a surprise
    return {0: 1, 1: 1, 2: 2, 3: 2, 4: 3}.get(day.weekday(), (day.toordinal() % 3) + 1)


def generate(day, secret: bytes = None) -> Challenge:
    secret = _SECRET if secret is None else secret
    seed = hashlib.sha256(secret + day.isoformat().encode()).digest()
    r = random.Random(seed)
    return r.choice(GENERATORS[difficulty_for(day)])(r)


def challenge_for(day, data: dict) -> Challenge:
    """A custom challenge queued for that day, or a generated one."""
    c = data.get("custom", {}).get(day.isoformat())
    if c:
        return Challenge("custom", c["difficulty"], c["prompt"], c["answer"], c["hint"])
    return generate(day)


# ------------------------------------------------------------ the feature

class CTF:
    def __init__(self, client: discord.Client, store, tz: ZoneInfo):
        self.client, self.store, self.tz = client, store, tz
        d = store.data.setdefault("ctf", {})
        for k, v in {"channel": None, "posted": [], "number": 0, "solves": {},
                     "hints": {}, "points": {}, "names": {}, "custom": {}}.items():
            d.setdefault(k, v)

    @property
    def d(self) -> dict:
        return self.store.data["ctf"]

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self):
        # A new challenge starts at 09:00; before that, yesterday's is still live.
        n = self.now()
        return (n - timedelta(days=1)).date() if n.time() < POST_AT else n.date()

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
        # Fall back to any text channel with "ctf" in its name
        for g in self.client.guilds:
            for ch in g.text_channels:
                if "ctf" in ch.name.lower():
                    self.d["channel"] = ch.id
                    self.store.save()
                    return ch
        return None

    def points_for(self, day, place: int, hinted: bool) -> int:
        c = challenge_for(day, self.d)
        pts = BASE_POINTS[c.difficulty] + (PLACE_BONUS[place] if place < len(PLACE_BONUS) else 0)
        return max(10, pts - (HINT_COST if hinted else 0))

    def challenge_embed(self, day, number: int, title_extra: str = "") -> discord.Embed:
        c = challenge_for(day, self.d)
        e = discord.Embed(
            title=f"🚩 CTF of the day #{number}{title_extra}",
            description=(f"Difficulty: {STARS[c.difficulty]} · {BASE_POINTS[c.difficulty]} pts "
                         f"(+{PLACE_BONUS[0]} for 1st)\n\n{c.prompt}\n\n"
                         "Answer privately with **/solve**. `flag{…}` or just the word both work.\n"
                         f"Stuck? **/ctf hint** (costs {HINT_COST} pts)."),
            colour=discord.Colour.dark_red())
        solved = self.d["solves"].get(day.isoformat(), [])
        e.set_footer(text=f"{len(solved)} solved so far · new challenge every day at 09:00")
        return e

    async def post_if_due(self) -> None:
        day = self.today()
        if day.isoformat() in self.d["posted"]:
            return
        ch = await self.channel()
        if ch is None:
            return
        self.d["number"] += 1
        self.d["posted"].append(day.isoformat())
        self.d["posted"] = self.d["posted"][-60:]
        self.store.save()
        # Reveal yesterday's answer if it was posted
        prev = day - timedelta(days=1)
        if prev.isoformat() in self.d["posted"]:
            pc = challenge_for(prev, self.d)
            n = len(self.d["solves"].get(prev.isoformat(), []))
            await ch.send(embed=discord.Embed(
                title="🔓 Yesterday's answer",
                description=f"The flag was **`flag{{{pc.answer}}}`** · {n} solver{'s' * (n != 1)}",
                colour=discord.Colour.dark_grey()))
        await ch.send(embed=self.challenge_embed(day, self.d["number"]))
        log.info("CTF #%s posted (%s)", self.d["number"], challenge_for(day, self.d).kind)

    # ---------------------------------------------------------- commands

    async def solve(self, inter: discord.Interaction, answer: str) -> None:
        day = self.today()
        key, uid = day.isoformat(), str(inter.user.id)
        if key not in self.d["posted"]:
            await inter.response.send_message("No CTF is live right now. Next one at 09:00 🚩",
                                              ephemeral=True)
            return
        solvers = self.d["solves"].setdefault(key, [])
        if uid in solvers:
            await inter.response.send_message("You already solved today's one 😎", ephemeral=True)
            return
        if normalise(answer) != normalise(challenge_for(day, self.d).answer):
            await inter.response.send_message("❌ Nope. Try again.", ephemeral=True)
            return
        place = len(solvers)
        hinted = uid in self.d["hints"].get(key, [])
        pts = self.points_for(day, place, hinted)
        solvers.append(uid)
        month = day.strftime("%Y-%m")
        board = self.d["points"].setdefault(month, {})
        board[uid] = board.get(uid, 0) + pts
        self.d["names"][uid] = inter.user.display_name
        self.store.save()
        ordinal = ["1st", "2nd", "3rd"][place] if place < 3 else f"{place + 1}th"
        await inter.response.send_message(
            f"✅ Correct! **+{pts} pts**. You're {ordinal} to solve today.", ephemeral=True)
        ch = await self.channel()
        if ch is not None:
            medal = ["🥇", "🥈", "🥉"][place] if place < 3 else "🏁"
            await ch.send(f"{medal} **{inter.user.display_name}** solved today's CTF "
                          f"({ordinal}!) +{pts}")

    async def hint(self, inter: discord.Interaction) -> None:
        day = self.today()
        key, uid = day.isoformat(), str(inter.user.id)
        if key not in self.d["posted"]:
            await inter.response.send_message("No CTF is live right now.", ephemeral=True)
            return
        users = self.d["hints"].setdefault(key, [])
        if uid not in users:
            users.append(uid)
            self.store.save()
        await inter.response.send_message(
            f"💡 {challenge_for(day, self.d).hint}\n*(−{HINT_COST} pts if you solve it)*",
            ephemeral=True)

    def leaderboard_embed(self) -> discord.Embed:
        month = self.today().strftime("%Y-%m")
        board = sorted(self.d["points"].get(month, {}).items(), key=lambda x: -x[1])[:10]
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} **{self.d['names'].get(u, u)}**: {p} pts"
                 for i, (u, p) in enumerate(board)]
        e = discord.Embed(title=f"🏆 CTF leaderboard · {datetime.strptime(month, '%Y-%m'):%B %Y}",
                          description="\n".join(lines) or "Nobody has scored yet. Be the first! 🚩",
                          colour=discord.Colour.gold())
        e.set_footer(text="Resets every month · the top of the board is crowned champion 👑")
        return e


# ------------------------------------------------------------------ wiring

def setup(client: discord.Client, store, tz: ZoneInfo) -> CTF:
    ctf = CTF(client, store, tz)

    group = app_commands.Group(name="ctf", description="CTF of the day 🚩")

    @group.command(name="today", description="Show today's challenge (only you see it)")
    async def today_cmd(inter: discord.Interaction) -> None:
        day = ctf.today()
        if day.isoformat() not in ctf.d["posted"]:
            await inter.response.send_message("No CTF is live right now. Next one at 09:00 🚩",
                                              ephemeral=True)
            return
        await inter.response.send_message(embed=ctf.challenge_embed(day, ctf.d["number"]),
                                          ephemeral=True)

    @group.command(name="hint", description=f"Get a hint for today's CTF (−{HINT_COST} pts)")
    async def hint_cmd(inter: discord.Interaction) -> None:
        await ctf.hint(inter)

    @group.command(name="leaderboard", description="This month's CTF leaderboard")
    async def board_cmd(inter: discord.Interaction) -> None:
        await inter.response.send_message(embed=ctf.leaderboard_embed())

    def is_admin(inter: discord.Interaction) -> bool:
        # default_permissions only works on top-level commands, so check here
        perms = getattr(inter.user, "guild_permissions", None)
        return bool(perms and (perms.manage_guild or perms.administrator))

    @group.command(name="add", description="Queue a custom challenge for a date (admins)")
    @app_commands.describe(date="Date it runs, e.g. 12/12/2026", prompt="The puzzle text",
                           answer="The answer (no flag{} needed)", hint="A hint",
                           difficulty="1 easy · 2 medium · 3 hard")
    async def add_cmd(inter: discord.Interaction, date: str, prompt: str, answer: str,
                      hint: str, difficulty: app_commands.Range[int, 1, 3] = 2) -> None:
        if not is_admin(inter):
            await inter.response.send_message("🔒 Admins only.", ephemeral=True)
            return
        try:
            day = datetime.strptime(date.strip(), "%d/%m/%Y").date()
        except ValueError:
            await inter.response.send_message("❌ Date should look like 12/12/2026",
                                              ephemeral=True)
            return
        ctf.d["custom"][day.isoformat()] = {"prompt": prompt, "answer": normalise(answer),
                                            "hint": hint, "difficulty": difficulty}
        ctf.store.save()
        await inter.response.send_message(f"✅ Custom CTF queued for {day:%a %d %b}.",
                                          ephemeral=True)

    @group.command(name="setchannel", description="Post the daily CTF in this channel (admins)")
    async def setchannel_cmd(inter: discord.Interaction) -> None:
        if not is_admin(inter):
            await inter.response.send_message("🔒 Admins only.", ephemeral=True)
            return
        ctf.d["channel"] = inter.channel_id
        ctf.store.save()
        await inter.response.send_message("✅ Daily CTF will be posted here.", ephemeral=True)
        await ctf.post_if_due()

    @app_commands.command(name="solve", description="Answer today's CTF (only you see the reply)")
    @app_commands.describe(answer="Your answer, e.g. flag{firewall} or just firewall")
    @app_commands.checks.cooldown(1, 5, key=lambda i: i.user.id)  # no brute forcing
    async def solve_cmd(inter: discord.Interaction, answer: str) -> None:
        await ctf.solve(inter, answer)

    client.tree.add_command(group)
    client.tree.add_command(solve_cmd)

    @tasks.loop(minutes=5)
    async def loop() -> None:
        try:
            await ctf.post_if_due()
        except Exception:
            log.exception("CTF post failed; will retry")

    @loop.before_loop
    async def before() -> None:
        await client.wait_until_ready()

    loop.start()
    return ctf
