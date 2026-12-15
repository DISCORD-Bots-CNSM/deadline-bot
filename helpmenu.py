"""/help: every bot command, sorted into sections, setup toggles last.

The list is built from the live command tree, so new commands show up by
themselves (anything not in SECTIONS lands under "Other").
"""
from __future__ import annotations

import discord
from discord import app_commands

# (key, title, top-level command names in display order)
SECTIONS = [
    ("college", "📚 College", ["deadline", "exams", "freedom", "cooked", "excuse", "quote"]),
    ("places", "🍔 Places to go", ["hangout", "eat", "coffee", "pub", "spots", "addspot", "removespot"]),
    ("football", "⚽ Football", ["united", "motor", "premierleague", "ekstraklasa", "football"]),
    ("ctf", "🚩 CTF", ["ctf", "solve"]),
    ("server", "🖥️ Server", ["server", "uptime", "speedtest"]),
    ("help", "❓ Help", ["help"]),
]
OTHER = ("other", "🧩 Other")
SETUP = ("setup", "⚙️ Setup & toggles (owner)")

# Owner-only top-level commands hidden from the / menu for normal members.
# Anyone with Manage Server (owner, admins) still sees them.
HIDDEN = {"dailyquote", "serveralerts", "setdriver"}

SETUP_MARKERS = ("owner only", "(admins)", "(owner)")

FIELD_LIMIT = 1024


def is_setup(cmd) -> bool:
    desc = (cmd.description or "").lower()
    return cmd.name in HIDDEN or any(m in desc for m in SETUP_MARKERS)


def leaves(cmd):
    """Yield every runnable command (expands groups and subgroups)."""
    if isinstance(cmd, app_commands.Group):
        for sub in cmd.commands:
            yield from leaves(sub)
    else:
        yield cmd


def sort_commands(commands) -> dict[str, list]:
    """Map section key -> list of leaf commands, in display order."""
    order = {}
    for i, (key, _title, names) in enumerate(SECTIONS):
        for j, name in enumerate(names):
            order[name] = (i, key, j)
    out: dict[str, list] = {key: [] for key, _t, _n in SECTIONS}
    out[OTHER[0]] = []
    out[SETUP[0]] = []
    tops = sorted(commands, key=lambda c: (order[c.name][0], order[c.name][2], "")
                  if c.name in order else (99, 0, c.name))
    for top in tops:
        key = order[top.name][1] if top.name in order else OTHER[0]
        for leaf in leaves(top):
            out[SETUP[0] if is_setup(leaf) else key].append(leaf)
    return out


def chunk(lines: list[str], limit: int = FIELD_LIMIT) -> list[str]:
    parts, cur = [], ""
    for line in lines:
        if cur and len(cur) + 1 + len(line) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        parts.append(cur)
    return parts


def short(text: str, n: int = 60) -> str:
    text = text or ""
    return text if len(text) <= n else text[: n - 1] + "…"


def setup(client: discord.Client) -> None:
    tree = client.tree
    ids: dict[str, int] = {}

    # Hide the owner toggles from members' / menu (must run before tree.sync()).
    for cmd in tree.get_commands():
        if cmd.name in HIDDEN and not isinstance(cmd, app_commands.Group):
            cmd.default_permissions = discord.Permissions(manage_guild=True)

    async def mention(cmd) -> str:
        if not ids:
            try:
                for c in await tree.fetch_commands():
                    ids[c.name] = c.id
            except discord.HTTPException:
                pass
        top = cmd.qualified_name.split(" ")[0]
        if top in ids:
            return f"</{cmd.qualified_name}:{ids[top]}>"
        return f"`/{cmd.qualified_name}`"

    titles = {key: title for key, title, _n in SECTIONS}
    titles[OTHER[0]] = OTHER[1]
    titles[SETUP[0]] = SETUP[1]
    choices = [app_commands.Choice(name=t, value=k) for k, t in titles.items()
               if k != "help"]

    @app_commands.command(name="help", description="Show all the bot's commands ❓")
    @app_commands.describe(section="Pick a section to see what each command does")
    @app_commands.choices(section=choices)
    async def help_cmd(inter: discord.Interaction,
                       section: app_commands.Choice[str] | None = None) -> None:
        groups = sort_commands(tree.get_commands())
        if section is None:
            embed = discord.Embed(
                title="🤖 Bot commands",
                description="Tap a command to use it. For what each one does: "
                            "`/help section:`",
                colour=discord.Colour.blurple())
            for key in [k for k, _t, _n in SECTIONS] + [OTHER[0], SETUP[0]]:
                cmds = groups.get(key) or []
                if not cmds or key == "help":
                    continue
                names = [await mention(c) for c in cmds]
                for i, part in enumerate(chunk(names_joined(names))):
                    embed.add_field(name=titles[key] if i == 0 else "​",
                                    value=part, inline=False)
        else:
            cmds = groups.get(section.value) or []
            embed = discord.Embed(title=titles[section.value],
                                  colour=discord.Colour.blurple())
            if not cmds:
                embed.description = "Nothing here right now."
            else:
                lines = [f"{await mention(c)} · {short(c.description)}" for c in cmds]
                parts = chunk(lines, 4000)
                embed.description = parts[0]
                for extra in parts[1:3]:
                    embed.add_field(name="​", value=extra[:FIELD_LIMIT], inline=False)
            if section.value == SETUP[0]:
                embed.set_footer(text="Only the server owner can run these.")
        await inter.response.send_message(embed=embed, ephemeral=True)

    tree.add_command(help_cmd)


def names_joined(names: list[str]) -> list[str]:
    """Commands as ' · '-separated lines, each line short enough for a field."""
    lines, cur = [], ""
    for n in names:
        if cur and len(cur) + 3 + len(n) > 300:
            lines.append(cur)
            cur = n
        else:
            cur = f"{cur} · {n}" if cur else n
    if cur:
        lines.append(cur)
    return lines
