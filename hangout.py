"""Where are we going? Food, cafe and hangout picker.

/eat        pick a random food place (reroll button)
/coffee     pick a random cafe (Brandon approved)
/pub        pick a random pub
/hangout    3 random options, people vote with buttons, winner announced
/addspot    add a place to the list
/spots      show the list
/removespot remove a place (whoever added it, or the server owner)
/setdriver  pick who gets pinged when Pallasgreen comes up (owner only)

Places live in the bot's data file under "spots", so the list grows over time.
Hooked into bot.py with:  import hangout  /  hangout.setup(client, STORE)
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from urllib.parse import quote_plus

import discord
from discord import app_commands

log = logging.getLogger("deadline-bot.hangout")

# Bump this when DEFAULT_SPOTS changes: the built-in places get replaced,
# places people added with /addspot are kept.
SPOTS_VERSION = 4

# kind, name, tags   (list pulled from Google Maps around Limerick, Dec 2026)
DEFAULT_SPOTS = [
    ("food", "Coqbull", "town"),
    ("activity", "Jetland Shopping Centre", "campus shopping"),
    ("activity", "Parkway Shopping Centre + Harvey Norman", "parkway shopping"),
    ("activity", "Crescent Shopping Centre", "crescent shopping"),
    ("food", "McDonald's Ennis Rd", "campus cheap late"),
    ("food", "McDonald's Crescent", "crescent cheap late"),
    ("food", "McDonald's Castletroy", "castletroy cheap late"),
    ("food", "KFC Ennis Rd", "campus cheap chicken"),
    ("food", "KFC Crescent", "crescent cheap chicken"),
    ("food", "KFC Childers Rd", "parkway cheap chicken"),
    ("food", "Burger King Coonagh", "campus cheap"),
    ("food", "Burger King O'Connell St", "town cheap"),
    ("food", "Supermac's & Papa John's O'Connell St", "town cheap late"),
    ("food", "Volcano Wings", "town chicken"),
    ("food", "Chicken Hut", "town cheap chicken"),
    ("food", "Chippy Chicken", "town cheap chicken"),
    ("food", "Boojum", "town cheap"),
    ("food", "Hangrys", "town"),
    ("food", "Vincenzo's Grill House", "town"),
    ("food", "West Lake Asian Street Food", "town"),
    ("food", "Lava Restaurant", "town"),
    ("food", "The Horse and Hound Bar", "town drinks"),
    ("food", "Student Corner (Harriston)", "campus cheap late"),
    ("food", "Cinema Café (Stix)", "town cheap"),
    ("food", "Bon Appétit", "town"),
    ("food", "ZAYN'z", "town"),
    ("food", "Sushi Tacori & Eyda Matcha Lab", "town"),
    ("food", "Gusto d'Italia", "town"),
    ("food", "TOKYO", "town"),
    ("food", "Babylon", "town"),
    ("food", "New Wokking Caherdavin", "campus"),
    ("food", "Shamrock Chinese Restaurant", "campus"),
    ("food", "The Hungry Lyons Ennis Rd", "campus"),
    ("food", "Happy Dough Lucky Ennis Rd", "campus pizza"),
    ("food", "PIZZA Guys", "campus pizza"),
    ("food", "Top Pizza Kebab & Fried Chicken", "town cheap late pizza"),
    ("food", "Hello Pizza", "town late pizza"),
    ("food", "Just Pizza and Kebab", "town late pizza"),
    ("food", "Sizzlers Pizza House", "town late pizza"),
    ("food", "Prime Pizza and Kebab", "town late pizza"),
    ("food", "King's Pizza", "campus late pizza"),
    ("food", "Pizza Bites", "late pizza"),
    ("food", "Good Food Outlet", "parkway cheap"),
    ("food", "The Paddocks (UL)", "castletroy cheap"),
    ("food", "Eden Restaurant (UL)", "castletroy cheap"),
    ("cafe", "Starbucks O'Connell St", "town"),
    ("cafe", "Starbucks Limerick Station", "town"),
    ("cafe", "Starbucks UL", "castletroy"),
    ("cafe", "Starbucks Castletroy", "castletroy"),
    ("cafe", "Starbucks Parkway", "parkway"),
    ("cafe", "Sodalicious (city)", "town sweet"),
    ("cafe", "Sodalicious Castletroy", "castletroy sweet"),
    ("cafe", "Rift Coffee", "town"),
    ("cafe", "The Buttery, Bedford Row", "town"),
    ("cafe", "Fika Coffee", "town"),
    ("cafe", "Hook & Ladder Sarsfield St", "town"),
    ("cafe", "Hook & Ladder Castletroy", "castletroy"),
    ("cafe", "Story Café", "town"),
    ("cafe", "Café Rosé", "town"),
    ("cafe", "Wildberry Cafe", "town"),
    ("cafe", "Aroma Coffee House", "town"),
    ("cafe", "MIA Café", "town"),
    ("cafe", "ARISE Speciality Coffee", "town"),
    ("cafe", "Best Boy Coffee", "campus"),
    ("cafe", "Chill The Beans Castletroy", "castletroy"),
    ("cafe", "No13 The Factory", "castletroy"),
    ("cafe", "Nana's Tea", "town sweet"),
    ("cafe", "Chatime Crescent", "crescent sweet"),
    ("activity", "Funworld (bowling, pool, arcade)", "campus games"),
    ("activity", "Vue Cinema", "campus"),
    ("activity", "Level Up Arcade Bar", "town games drinks"),
    ("activity", "Arena 5 (glow golf, bowling)", "games"),
    ("activity", "Jurassic Par Mini-Golf", "games"),
    ("activity", "Jumplanes Trampolines", "games"),
    ("activity", "Escape Limerick (escape rooms)", "town games"),
    ("activity", "King John's Castle", "town outdoors"),
    ("activity", "Medieval Quarter walk", "town outdoors"),
    ("activity", "People's Park", "town outdoors cheap"),
    ("activity", "Arthur's Quay Park", "town outdoors cheap"),
    ("activity", "Arthur's Quay Shopping Centre", "town shopping"),
    ("activity", "Limerick One Shopping Park", "parkway shopping"),
    ("activity", "Castletroy Town Centre", "castletroy shopping"),
    ("activity", "Ennis Road Retail Centre", "campus shopping"),
    ("shop", "Lidl Ennis Rd", "campus groceries cheap"),
    ("shop", "Lidl Dock Rd", "groceries cheap"),
    ("shop", "Lidl Roxboro", "groceries cheap"),
    ("shop", "ALDI City Centre", "town groceries cheap"),
    ("shop", "ALDI Dooradoyle", "crescent groceries cheap"),
    ("shop", "ALDI Roxboro", "groceries cheap"),
    ("shop", "Tesco Arthur's Quay", "town groceries"),
    ("shop", "Tesco Watch House Cross", "groceries"),
    ("shop", "Tesco Roxboro", "groceries"),
    ("shop", "Dunnes Stores Jetland", "campus groceries"),
    ("shop", "Penneys O'Connell St", "town shopping cheap"),
    ("shop", "Penneys Crescent", "crescent shopping cheap"),
    ("shop", "JD Sports Crescent", "crescent shopping"),
    ("shop", "Smyths Toys Ennis Rd", "campus games"),
    ("shop", "Smyths Toys Parkway", "parkway games"),
    ("shop", "The Gathering (board games)", "town games"),
    ("shop", "The Trading Post (cards & collectibles)", "town games"),
    # --- pubs (top 20, Dec 2026) ---
    ("pub", "The Locke Bar", "town grub music sports"),
    ("pub", "Dolan's", "music grub late"),
    ("pub", "JJ Bowles (Limerick's oldest pub)", "music sports"),
    ("pub", "Mother Macs", "town"),
    ("pub", "Nancy Blakes", "town late music sports"),
    ("pub", "Jerry Flannery's", "town music sports"),
    ("pub", "The Glen Tavern", "town grub music sports"),
    ("pub", "The Old Quarter", "town grub music sports"),
    ("pub", "Mickey Martin's", "town music sports"),
    ("pub", "Tom Collins' Bar", "town"),
    ("pub", "The Curragower", "grub music"),
    ("pub", "The Horse and Hound", "grub sports"),
    ("pub", "Flannery's Bar", "town music sports"),
    ("pub", "The White House", "town music sports"),
    ("pub", "The Commercial", "town music"),
    ("pub", "Charlie Malone's", "music sports"),
    ("pub", "Timmy Martins", "town sports"),
    ("pub", "The Tavern", "town music sports"),
    ("pub", "Woodfield Gastro Bar", "campus grub sports"),
    ("pub", "Phil Flannery's", "town grub sports"),
    ("pub", "Gerry Power's", "town music late"),
]

TAGS = sorted({t for _, _, tags in DEFAULT_SPOTS for t in tags.split()})
KINDS = {"food": ("🍔", "Food"), "cafe": ("☕", "Cafés"),
         "activity": ("🎳", "Things to do"), "shop": ("🛒", "Shops"),
         "pub": ("🍺", "Pubs")}
NUMBERS = ["1️⃣", "2️⃣", "3️⃣"]
BRANDON = "Brandon will love this ☕"

# Easter egg
PALLASGREEN_CHANCE = 0.08
PALLASGREEN = {"name": "Pallasgreen 🚜", "kind": "activity", "tags": ["far"], "egg": True}


def spots(store) -> list[dict]:
    d = store.data
    if d.get("spots_version", 0) < SPOTS_VERSION:
        mine = [s for s in d.get("spots", []) if s.get("added_by")]
        built_in = [{"name": n, "kind": k, "tags": t.split(), "added_by": None}
                    for k, n, t in DEFAULT_SPOTS]
        names = {s["name"].lower() for s in built_in}
        d["spots"] = built_in + [s for s in mine if s["name"].lower() not in names]
        d["spots_version"] = SPOTS_VERSION
        store.save()
    return d["spots"]


def pick(pool: list[dict], kind: str | None = None, tag: str | None = None,
         n: int = 1, exclude: str | None = None) -> list[dict]:
    choices = [s for s in pool
               if (not kind or s["kind"] == kind)
               and (not tag or tag in s["tags"])
               and s["name"] != exclude]
    return random.sample(choices, min(n, len(choices)))


def maps_url(s: dict) -> str:
    q = re.sub(r"\s*\(.*?\)", "", s["name"]).replace("🚜", "").strip()
    if "limerick" not in q.lower():
        q += ", Co. Limerick" if s.get("egg") else ", Limerick"
    return "https://www.google.com/maps/search/?api=1&query=" + quote_plus(q)


def link(s: dict) -> str:
    # <...> stops Discord showing a big preview card for the link
    return f"[**{s['name']}**](<{maps_url(s)}>)"


def label(s: dict, tags: bool = True) -> str:
    emoji = KINDS.get(s["kind"], ("📍",))[0]
    out = f"{emoji} {link(s)}"
    if tags and s["tags"]:
        out += f"  ({' · '.join(s['tags'])})"
    if s["kind"] == "cafe":
        out += f"\n-# {BRANDON}"
    return out


def driver_ping(store) -> str:
    uid = store.data.get("pallasgreen_driver")
    return f"<@{uid}>" if uid else "**Adam**"


def pallasgreen_msg(store, who: discord.abc.User) -> str:
    return (f"🚜 {link(PALLASGREEN)}. The bot has spoken.\n"
            f"{driver_ping(store)} start the car, you're driving **Ernest** home 🛣️")


TAG_CHOICES = [app_commands.Choice(name=t, value=t) for t in TAGS][:25]
KIND_CHOICES = [app_commands.Choice(name=v[1], value=k) for k, v in KINDS.items()]


class Reroll(discord.ui.View):
    def __init__(self, store, kind: str, tag: str | None, current: str):
        super().__init__(timeout=300)
        self.store, self.kind, self.tag, self.current = store, kind, tag, current

    @discord.ui.button(label="Nah, reroll", emoji="🎲", style=discord.ButtonStyle.secondary)
    async def reroll(self, inter: discord.Interaction, _button: discord.ui.Button) -> None:
        if random.random() < PALLASGREEN_CHANCE / 2:
            await inter.response.edit_message(content=pallasgreen_msg(self.store, inter.user),
                                              view=None)
            return
        got = pick(spots(self.store), self.kind, self.tag, exclude=self.current)
        if not got:
            await inter.response.send_message("That's the only option, you're going there 😤",
                                              ephemeral=True)
            return
        self.current = got[0]["name"]
        await inter.response.edit_message(
            content=f"🎲 Okay fine. New pick: {label(got[0])}\n-# rerolled by {inter.user.display_name}",
            view=self)


class Vote(discord.ui.View):
    def __init__(self, options: list[dict], minutes: int, starter_id: int | None = None,
                 on_reroll=None, on_cancel=None):
        super().__init__(timeout=minutes * 60 + 30)
        self.options = options
        self.votes: dict[int, int] = {}          # user id -> option index
        self.starter_id = starter_id
        self._on_reroll, self._on_cancel = on_reroll, on_cancel
        for i, s in enumerate(options):
            b = discord.ui.Button(label=s["name"][:80], emoji=NUMBERS[i],
                                  style=discord.ButtonStyle.primary, row=0)
            b.callback = self._make_cb(i)
            self.add_item(b)
        if on_reroll:
            b = discord.ui.Button(label="New options", emoji="🔄",
                                  style=discord.ButtonStyle.secondary, row=1)
            b.callback = self._reroll
            self.add_item(b)
        if on_cancel:
            b = discord.ui.Button(label="Cancel", emoji="✖️",
                                  style=discord.ButtonStyle.danger, row=1)
            b.callback = self._cancel
            self.add_item(b)

    def _make_cb(self, i: int):
        async def cb(inter: discord.Interaction) -> None:
            changed = inter.user.id in self.votes and self.votes[inter.user.id] != i
            self.votes[inter.user.id] = i
            verb = "Changed your vote to" if changed else "Voted for"
            await inter.response.send_message(f"{verb} {self.options[i]['name']} ✅",
                                              ephemeral=True)
        return cb

    def _allowed(self, inter: discord.Interaction) -> bool:
        g = inter.guild
        return inter.user.id == self.starter_id or (g is not None and inter.user.id == g.owner_id)

    async def _reroll(self, inter: discord.Interaction) -> None:
        if not self._allowed(inter):
            await inter.response.send_message("🔒 Only whoever started the vote can reroll it.",
                                              ephemeral=True)
            return
        await self._on_reroll(inter)

    async def _cancel(self, inter: discord.Interaction) -> None:
        if not self._allowed(inter):
            await inter.response.send_message("🔒 Only whoever started the vote can cancel it.",
                                              ephemeral=True)
            return
        await self._on_cancel(inter)

    def counts(self) -> list[int]:
        c = [0] * len(self.options)
        for i in self.votes.values():
            c[i] += 1
        return c


def setup(client: discord.Client, store) -> None:
    spots(store)  # seed / upgrade the list on start

    async def random_pick(inter: discord.Interaction, kind: str, tag: str | None,
                          intro: str) -> None:
        if random.random() < PALLASGREEN_CHANCE:
            await inter.response.send_message(pallasgreen_msg(store, inter.user))
            return
        got = pick(spots(store), kind, tag)
        if not got:
            await inter.response.send_message(
                f"Nothing tagged **{tag}** yet. Add one with /addspot", ephemeral=True)
            return
        await inter.response.send_message(f"{intro} {label(got[0])}",
                                          view=Reroll(store, kind, tag, got[0]["name"]))

    @app_commands.command(name="eat", description="Can't decide where to eat? I'll pick 🍔")
    @app_commands.describe(tag="Only pick places with this tag (area, cheap, late...)")
    @app_commands.choices(tag=TAG_CHOICES)
    async def eat_cmd(inter: discord.Interaction,
                      tag: app_commands.Choice[str] | None = None) -> None:
        await random_pick(inter, "food", tag.value if tag else None, "🍔 You're going to")

    @app_commands.command(name="coffee", description="Pick a café for you ☕")
    @app_commands.describe(tag="Only pick cafés with this tag (area...)")
    @app_commands.choices(tag=TAG_CHOICES)
    async def coffee_cmd(inter: discord.Interaction,
                         tag: app_commands.Choice[str] | None = None) -> None:
        await random_pick(inter, "cafe", tag.value if tag else None, "☕ Coffee at")

    @app_commands.command(name="pub", description="Pick a pub for you 🍺")
    @app_commands.describe(tag="Only pick pubs with this tag (town, music, sports, late...)")
    @app_commands.choices(tag=TAG_CHOICES)
    async def pub_cmd(inter: discord.Interaction,
                      tag: app_commands.Choice[str] | None = None) -> None:
        await random_pick(inter, "pub", tag.value if tag else None, "🍺 Pints at")

    @app_commands.command(name="hangout", description="Vote between 3 random places 🗳️")
    @app_commands.describe(kind="Food, cafés, things to do or shops (empty = anything)",
                           tag="Only places with this tag",
                           minutes="How long the vote stays open (default 10)")
    @app_commands.choices(kind=KIND_CHOICES, tag=TAG_CHOICES)
    async def hangout_cmd(inter: discord.Interaction,
                          kind: app_commands.Choice[str] | None = None,
                          tag: app_commands.Choice[str] | None = None,
                          minutes: app_commands.Range[int, 1, 60] = 10) -> None:
        kv, tv = (kind.value if kind else None), (tag.value if tag else None)
        starter = inter.user

        def fresh(exclude: set[str] = frozenset()) -> list[dict]:
            pool = [s for s in spots(store)
                    if (not kv or s["kind"] == kv) and (not tv or tv in s["tags"])]
            unseen = [s for s in pool if s["name"] not in exclude]
            opts = random.sample(unseen if len(unseen) >= 2 else pool, min(3, len(pool)))
            if len(opts) == 3 and random.random() < PALLASGREEN_CHANCE * 2:
                opts[random.randrange(3)] = PALLASGREEN
            return opts

        options = fresh()
        if len(options) < 2:
            await inter.response.send_message(
                "Not enough places match that to vote on. Add more with /addspot", ephemeral=True)
            return

        state = {"options": options, "view": None, "task": None, "round": 0}

        def text() -> str:
            lines = "\n".join(f"{NUMBERS[i]} {label(s, tags=False)}"
                              for i, s in enumerate(state["options"]))
            again = f" · reroll #{state['round']}" if state["round"] else ""
            return (f"🗳️ **Where are we going?** ({starter.display_name} asked)\n{lines}\n"
                    f"-# Vote with the buttons · closes in {minutes} min{again}")

        async def close(view: Vote, options: list[dict]) -> None:
            await asyncio.sleep(minutes * 60)
            view.stop()
            counts = view.counts()
            for item in view.children:
                item.disabled = True
            win = None
            if not any(counts):
                result = "Nobody voted 💀 Guess you're staying in."
            else:
                top = max(counts)
                winners = [i for i, c in enumerate(counts) if c == top]
                win = options[random.choice(winners)]
                tie = " (tie, so I picked 🎲)" if len(winners) > 1 else ""
                result = f"🏆 {link(win)} wins with {top} vote{'s' * (top != 1)}{tie}!"
                if win.get("egg"):
                    result += (f"\n{driver_ping(store)} the people have spoken. "
                               f"Start the car, you're driving **Ernest** home to Pallasgreen 🚜")
                elif win["kind"] == "cafe":
                    result += f"\n-# {BRANDON}"
            tally = "\n".join(f"{NUMBERS[i]} {s['name']}: {counts[i]}"
                              for i, s in enumerate(options))
            try:
                await msg.edit(content=f"🗳️ **Vote closed**\n{tally}\n\n{result}", view=view)
                await msg.reply(result)
            except discord.HTTPException:
                log.exception("Couldn't close hangout vote")

        def start() -> Vote:
            view = Vote(state["options"], minutes, starter.id, on_reroll=reroll, on_cancel=cancel)
            state["view"] = view
            return view

        def stop_current() -> None:
            if state["task"]:
                state["task"].cancel()
            if state["view"]:
                state["view"].stop()

        async def reroll(i: discord.Interaction) -> None:
            stop_current()
            state["options"] = fresh({s["name"] for s in state["options"]})
            state["round"] += 1
            view = start()
            await i.response.edit_message(content=text(), view=view)
            state["task"] = asyncio.create_task(close(view, state["options"]))

        async def cancel(i: discord.Interaction) -> None:
            stop_current()
            await i.response.edit_message(
                content=f"✖️ **Vote cancelled** by {i.user.display_name}.", view=None)

        view = start()
        await inter.response.send_message(text(), view=view)
        msg = await inter.original_response()
        state["task"] = asyncio.create_task(close(view, state["options"]))

    @app_commands.command(name="addspot", description="Add a place to the list")
    @app_commands.describe(name="Name of the place", kind="What kind of place",
                           tags="Optional tags, comma separated, e.g. town, cheap, late")
    @app_commands.choices(kind=KIND_CHOICES)
    async def addspot_cmd(inter: discord.Interaction, name: str,
                          kind: app_commands.Choice[str], tags: str = "") -> None:
        name = name.strip()[:80]
        pool = spots(store)
        if any(s["name"].lower() == name.lower() for s in pool):
            await inter.response.send_message("That one's already on the list 👍", ephemeral=True)
            return
        tag_list = [t.strip().lower() for t in tags.split(",") if t.strip()][:5]
        pool.append({"name": name, "kind": kind.value, "tags": tag_list,
                     "added_by": inter.user.id})
        store.save()
        await inter.response.send_message(f"✅ Added {label(pool[-1])}")

    @app_commands.command(name="spots", description="Show the places on the list")
    @app_commands.describe(kind="Only show one kind")
    @app_commands.choices(kind=KIND_CHOICES)
    async def spots_cmd(inter: discord.Interaction,
                        kind: app_commands.Choice[str] | None = None) -> None:
        pool = spots(store)
        kinds = [kind.value] if kind else list(KINDS)
        embeds, e, size = [], None, 0
        for k in kinds:
            names = [s["name"] for s in pool if s["kind"] == k]
            if not names:
                continue
            emoji, title = KINDS[k]
            chunks, cur = [], ""
            for n in names:
                line = f"• {n}\n"
                if len(cur) + len(line) > 1000:
                    chunks.append(cur)
                    cur = ""
                cur += line
            chunks.append(cur)
            for j, chunk in enumerate(chunks):
                if e is None or size + len(chunk) > 5000 or len(e.fields) >= 20:
                    e = discord.Embed(title="📍 Our spots" if not embeds else None,
                                      colour=discord.Colour.orange())
                    embeds.append(e)
                    size = 0
                name = f"{emoji} {title} ({len(names)})" if j == 0 else "​"
                if k == "cafe" and j == 0:
                    name += f" · {BRANDON}"
                e.add_field(name=name, value=chunk, inline=True)
                size += len(chunk) + len(name)
        if not embeds:
            await inter.response.send_message("Nothing on the list yet.", ephemeral=True)
            return
        embeds[-1].set_footer(text="/addspot to add · /eat /coffee to pick · /hangout to vote")
        await inter.response.send_message(embeds=embeds[:10], ephemeral=True)

    async def spot_autocomplete(_inter: discord.Interaction, current: str):
        return [app_commands.Choice(name=s["name"], value=s["name"])
                for s in spots(store) if current.lower() in s["name"].lower()][:25]

    def is_admin(inter: discord.Interaction) -> bool:
        # server owner only
        return inter.guild is not None and inter.user.id == inter.guild.owner_id

    @app_commands.command(name="removespot", description="Remove a place from the list")
    @app_commands.describe(name="The place to remove")
    @app_commands.autocomplete(name=spot_autocomplete)
    async def removespot_cmd(inter: discord.Interaction, name: str) -> None:
        pool = spots(store)
        s = next((s for s in pool if s["name"] == name), None)
        if not s:
            await inter.response.send_message("Couldn't find that one.", ephemeral=True)
            return
        if not is_admin(inter) and s.get("added_by") != inter.user.id:
            await inter.response.send_message("🔒 Only whoever added it (or the server owner) can remove it.",
                                              ephemeral=True)
            return
        pool.remove(s)
        store.save()
        await inter.response.send_message(f"🗑️ Removed **{name}**", ephemeral=True)

    @app_commands.command(name="setdriver", description="Who drives when the bot picks Pallasgreen 🚜 (owner only)")
    @app_commands.describe(driver="The designated driver")
    async def setdriver_cmd(inter: discord.Interaction, driver: discord.User) -> None:
        if not is_admin(inter):
            await inter.response.send_message("🔒 Server owner only.", ephemeral=True)
            return
        store.data["pallasgreen_driver"] = driver.id
        store.save()
        await inter.response.send_message(
            f"🚜 {driver.mention} is now the official Pallasgreen driver. No refunds.")

    for cmd in (eat_cmd, coffee_cmd, pub_cmd, hangout_cmd, addspot_cmd, spots_cmd,
                removespot_cmd, setdriver_cmd):
        client.tree.add_command(cmd)
