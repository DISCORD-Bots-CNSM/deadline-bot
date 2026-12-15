import asyncio
import io
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image

import football
import standings


def fixture(key):
    count = standings.LEAGUES[key][1]
    header = "".join(f"<th>{h}</th>" for h in standings.HEADERS)
    rows = []
    for pos in range(1, count + 1):
        name = football.TEAMS[key]["name"] if pos == 7 else f"Club {pos}"
        cells = (pos, f"<a>{name}</a> <sup>[a]</sup>", 3, 1, 0, 2, 1, 3, "−2", 3)
        rows.append("<tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr>")
    return f"<table><tr>{header}</tr>{''.join(rows)}</table>"


def interaction(files=True):
    return SimpleNamespace(response=AsyncMock(), followup=AsyncMock(),
                           app_permissions=discord.Permissions(attach_files=files, embed_links=True))


class StandingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        client = discord.Client(intents=discord.Intents.none())
        client.tree = discord.app_commands.CommandTree(client)
        standings.setup(client, football.TEAMS)
        self.tree = client.tree

    def test_rollover(self):
        self.assertEqual(standings.season(datetime(2027, 6, 30)), "2026–27")
        self.assertEqual(standings.season(datetime(2027, 7, 1)), "2027–28")

    def test_reject_partial(self):
        with self.assertRaises(ValueError):
            standings.parse(fixture("motor"), 20)

    async def test_commands_and_highlights(self):
        for command, key, colour in [("premierleague", "united", (218, 41, 28)),
                                     ("ekstraklasa", "motor", (255, 210, 0))]:
            count = standings.LEAGUES[key][1]
            rows = standings.parse(fixture(key), count)
            self.assertEqual(rows[6][8], -2)
            call = self.tree.get_command(command).callback
            image, text = interaction(), interaction(False)
            with patch.object(standings, "fetch", return_value=rows) as fetch:
                await asyncio.gather(call(image), call(text))
                fetch.assert_awaited_once()
            args = image.followup.send.await_args.kwargs
            self.assertIn("#7", args["embed"].description)
            if "file" in args:
                with Image.open(io.BytesIO(args["file"].fp.getvalue())) as png:
                    self.assertEqual(png.getpixel((20, 116 + 54 * 7)), colour)
            body = text.followup.send.await_args.args[0]
            self.assertIn(football.TEAMS[key]["name"], body)
            self.assertIn("🔴" if key == "united" else "🟡", body)
            self.assertIn(f"{count}. Club {count}", body)

    async def test_failed_fetch_backoff(self):
        call = self.tree.get_command("ekstraklasa").callback
        with patch.object(standings, "fetch", side_effect=ValueError) as fetch:
            first, second = interaction(), interaction()
            await call(first)
            await call(second)
            fetch.assert_awaited_once()
            self.assertIn("View standings", second.followup.send.await_args.args[0])
