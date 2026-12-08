"""Where are we going? Food and hangout picker.

/eat        pick a random food place (with a reroll button)
/hangout    3 random options, people vote with buttons, winner announced
/addspot    add a place to the list
/spots      show the list
/removespot remove a place (whoever added it, or admins)

Places live in the bot's data file under "spots", so the list grows over time.
Hooked into bot.py with:  import hangout  /  hangout.setup(client, STORE)
"""

from __future__ import annotations

import asyncio
import logging
import random

import discord
from discord import app_commands

log = logging.getLogger("deadline-bot.hangout")

TAGS = ["cheap", "late", "campus", "town", "drinks", "games", "shopping"]

# Starting list. Anyone can add more with /addspot.
DEFAULT_SPOTS = [
    # the usual
    {"name": "Coqbull", "kind": "food", "tags": ["town"]},
    {"name": "Jetland", "kind": "activity", "tags": ["campus", "shopping"]},
    {"name": "Parkway + Harvey Norman", "kind": "activity", "tags": ["shopping"]},
    {"name": "The Crescent", "kind": "activity", "tags": ["shopping"]},
    # extras
    {"name": "Student Corner (Harriston)", "kind": "food", "tags": ["cheap", "late", "campus"]},
    {"name": "Top Pizza Kebab & Fried Chicken", "kind": "food", "tags": ["cheap", "late", "town"]},
    {"name": "Cinema Café (Stix)", "kind": "food", "tags": ["cheap", "town"]},
    {"name": "Funworld (bowling, pool, arcade)", "kind": "activity", "tags": ["campus", "games"]},
    {"name": "Level Up Arcade Bar", "kind": "activity", "tags": ["town", "drinks", "games"]},
    {"name": "Arena 5 (glow golf, bowling)", "kind": "activity", "tags": ["games"]},
]

KIND_EMOJI = {"food": "🍔", "activity": "📍"}
NUMBERS = ["1️⃣", "2️⃣", "3️⃣"]


def spots(store) -> list[dict]:
    if "spots" not in store.data:
        store.data["spots"] = [dict(s, added_by=None) for s in DEFAULT_SPOTS]
        store.save()
    return store.data["spots"]


def pick(pool: list[dict], kind: str | None = None, tag: str | None = None,
         n: int = 1, exclude: str | None = None) -> list[dict]:
    choices = [s for s in pool
               if (not kind or s["kind"] == kind)
               and (not tag or tag in s["tags"])
               and s["name"] != exclude]
    return random.sample(choices, min(n, len(choices)))


def label(s: dict) -> str:
    tags = " · ".join(s["tags"])
    return f"{KIND_EMOJI.get(s['kind'], '📍')} **{s['name']}**" + (f"  ({tags})" if tags else "")


TAG_CHOICES = [app_commands.Choice(name=t, value=t) for t in TAGS]
KIND_CHOICES = [app_commands.Choice(name="food", value="food"),
                app_commands.Choice(name="activity", value="activity")]


class Reroll(discord.ui.View):
    def __init__(self, store, tag: str | None, current: str):
        super().__init__(timeout=300)
        self.store, self.tag, self.current = store, tag, current

    @discord.ui.button(label="Nah, reroll", emoji="🎲", style=discord.ButtonStyle.secondary)
    async def reroll(self, inter: discord.Interaction, _button: discord.ui.Button) -> None:
        got = pick(spots(self.store), "food", self.tag, exclude=self.current)
        if not got:
            await inter.response.send_message("That's the only option, you're going there 😤",
                                              ephemeral=True)
            return
        self.current = got[0]["name"]
        await inter.response.edit_message(
            content=f"🎲 Okay fine. New pick: {label(got[0])}\n-# rerolled by {inter.user.display_name}",
            view=self)


class Vote(discord.ui.View):
    def __init__(self, options: list[dict], minutes: int):
        super().__init__(timeout=minutes * 60 + 30)
        self.options = options
        self.votes: dict[int, int] = {}          # user id -> option index
        for i, s in enumerate(options):
            b = discord.ui.Button(label=s["name"][:80], emoji=NUMBERS[i],
                                  style=discord.ButtonStyle.primary)
            b.callback = self._make_cb(i)
            self.add_item(b)

    def _make_cb(self, i: int):
        async def cb(inter: discord.Interaction) -> None:
            changed = inter.user.id in self.votes and self.votes[inter.user.id] != i
            self.votes[inter.user.id] = i
            verb = "Changed your vote to" if changed else "Voted for"
            await inter.response.send_message(f"{verb} {self.options[i]['name']} ✅",
                                              ephemeral=True)
        return cb

    def counts(self) -> list[int]:
        c = [0] * len(self.options)
        for i in self.votes.values():
            c[i] += 1
        return c


def setup(client: discord.Client, store) -> None:
    spots(store)  # seed the list on first run

    @app_commands.command(name="eat", description="Can't decide where to eat? I'll pick 🍔")
    @app_commands.describe(tag="Only pick places with this tag")
    @app_commands.choices(tag=TAG_CHOICES)
    async def eat_cmd(inter: discord.Interaction,
                      tag: app_commands.Choice[str] | None = None) -> None:
        t = tag.value if tag else None
        got = pick(spots(store), "food", t)
        if not got:
            await inter.response.send_message(
                f"No food places tagged **{t}** yet. Add one with /addspot", ephemeral=True)
            return
        await inter.response.send_message(f"🍔 You're going to {label(got[0])}",
                                          view=Reroll(store, t, got[0]["name"]))

    @app_commands.command(name="hangout", description="Vote between 3 random places 🗳️")
    @app_commands.describe(kind="Food, activity, or leave empty for both",
                           tag="Only places with this tag",
                           minutes="How long the vote stays open (default 10)")
    @app_commands.choices(kind=KIND_CHOICES, tag=TAG_CHOICES)
    async def hangout_cmd(inter: discord.Interaction,
                          kind: app_commands.Choice[str] | None = None,
                          tag: app_commands.Choice[str] | None = None,
                          minutes: app_commands.Range[int, 1, 60] = 10) -> None:
        options = pick(spots(store), kind.value if kind else None, tag.value if tag else None, n=3)
        if len(options) < 2:
            await inter.response.send_message(
                "Not enough places match that to vote on. Add more with /addspot", ephemeral=True)
            return
        view = Vote(options, minutes)
        lines = "\n".join(f"{NUMBERS[i]} {label(s)}" for i, s in enumerate(options))
        await inter.response.send_message(
            f"🗳️ **Where are we going?** ({inter.user.display_name} asked)\n{lines}\n"
            f"-# Vote with the buttons · closes in {minutes} min", view=view)
        msg = await inter.original_response()

        async def close() -> None:
            await asyncio.sleep(minutes * 60)
            view.stop()
            counts = view.counts()
            for item in view.children:
                item.disabled = True
            if not any(counts):
                result = "Nobody voted 💀 Guess you're staying in."
            else:
                top = max(counts)
                winners = [i for i, c in enumerate(counts) if c == top]
                w = random.choice(winners)
                tie = " (tie, so I picked 🎲)" if len(winners) > 1 else ""
                result = f"🏆 **{options[w]['name']}** wins with {top} vote{'s' * (top != 1)}{tie}!"
            tally = "\n".join(f"{NUMBERS[i]} {s['name']}: {counts[i]}"
                              for i, s in enumerate(options))
            try:
                await msg.edit(content=f"🗳️ **Vote closed**\n{tally}\n\n{result}", view=view)
                await msg.reply(result)
            except discord.HTTPException:
                log.exception("Couldn't close hangout vote")

        asyncio.create_task(close())

    @app_commands.command(name="addspot", description="Add a place to the /eat and /hangout list")
    @app_commands.describe(name="Name of the place", kind="Food or activity",
                           tags="Optional tags, comma separated: " + ", ".join(TAGS))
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

    @app_commands.command(name="spots", description="Show every place on the list")
    async def spots_cmd(inter: discord.Interaction) -> None:
        pool = spots(store)
        food = "\n".join(label(s) for s in pool if s["kind"] == "food") or "None yet"
        act = "\n".join(label(s) for s in pool if s["kind"] == "activity") or "None yet"
        e = discord.Embed(title="📍 Our spots", colour=discord.Colour.orange())
        e.add_field(name="🍔 Food", value=food[:1024], inline=False)
        e.add_field(name="🎳 Things to do", value=act[:1024], inline=False)
        e.set_footer(text="/addspot to add · /eat to pick · /hangout to vote")
        await inter.response.send_message(embed=e)

    async def spot_autocomplete(_inter: discord.Interaction, current: str):
        return [app_commands.Choice(name=s["name"], value=s["name"])
                for s in spots(store) if current.lower() in s["name"].lower()][:25]

    @app_commands.command(name="removespot", description="Remove a place from the list")
    @app_commands.describe(name="The place to remove")
    @app_commands.autocomplete(name=spot_autocomplete)
    async def removespot_cmd(inter: discord.Interaction, name: str) -> None:
        pool = spots(store)
        s = next((s for s in pool if s["name"] == name), None)
        if not s:
            await inter.response.send_message("Couldn't find that one.", ephemeral=True)
            return
        perms = getattr(inter.user, "guild_permissions", None)
        admin = bool(perms and (perms.manage_guild or perms.administrator))
        if not admin and s.get("added_by") != inter.user.id:
            await inter.response.send_message("🔒 Only whoever added it (or an admin) can remove it.",
                                              ephemeral=True)
            return
        pool.remove(s)
        store.save()
        await inter.response.send_message(f"🗑️ Removed **{name}**", ephemeral=True)

    for cmd in (eat_cmd, hangout_cmd, addspot_cmd, spots_cmd, removespot_cmd):
        client.tree.add_command(cmd)
