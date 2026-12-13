import unittest
from unittest.mock import AsyncMock

import football


class DummyStore:
    def __init__(self):
        self.data = {}

    def save(self):
        pass


class MotorLossRoastTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fb = football.Football(client=None, store=DummyStore())
        self.channel = AsyncMock()

    def _event(self, hs: int, as_: int, *, motor_home: bool = True) -> dict:
        if motor_home:
            home, away = "Motor Lublin", "Legia Warsaw"
            home_id, away_id = football.TEAMS["motor"]["id"], "999999"
        else:
            home, away = "Legia Warsaw", "Motor Lublin"
            home_id, away_id = "999999", football.TEAMS["motor"]["id"]
        return {
            "id": "12345",
            "home": home,
            "away": away,
            "home_id": home_id,
            "away_id": away_id,
            "hs": hs,
            "as": as_,
            "status": "FT",
            "league": "Polish Ekstraklasa",
            "round": "1",
            "venue": "Arena Lublin",
            "ko": "2026-12-13T18:00:00+00:00",
        }

    def test_motor_loss_folder_has_image(self):
        self.assertTrue(football.pics("motor_loss"))

    async def test_motor_loss_posts_score_then_roast_with_image(self):
        await self.fb.full_time(self.channel, "motor", self._event(0, 2, motor_home=True))

        self.assertEqual(self.channel.send.await_count, 2)
        score_call, roast_call = self.channel.send.await_args_list

        embed = score_call.kwargs["embed"]
        self.assertTrue(any("Worst player:" in f.value for f in embed.fields))

        roast_msg = roast_call.args[0]
        self.assertIn("Motor Lublin lost **0–2**", roast_msg)
        self.assertIn("Motor Lublin fans", roast_msg)
        self.assertIn("file", roast_call.kwargs)
        roast_call.kwargs["file"].close()

    async def test_motor_away_loss_mentions_configured_roast_user(self):
        self.fb.d["motor_roast"] = 123456789
        await self.fb.full_time(self.channel, "motor", self._event(3, 1, motor_home=False))

        self.assertEqual(self.channel.send.await_count, 2)
        roast_call = self.channel.send.await_args_list[1]
        roast_msg = roast_call.args[0]
        self.assertIn("Motor Lublin lost **3–1**", roast_msg)
        self.assertIn("<@123456789>", roast_msg)
        self.assertIn("file", roast_call.kwargs)
        roast_call.kwargs["file"].close()

    async def test_motor_win_does_not_roast_or_attach_image(self):
        await self.fb.full_time(self.channel, "motor", self._event(2, 1, motor_home=True))

        self.channel.send.assert_awaited_once()
        embed = self.channel.send.call_args.kwargs["embed"]
        self.assertFalse(any("Worst player:" in f.value for f in embed.fields))

    async def test_motor_draw_adds_worst_player_but_does_not_roast(self):
        await self.fb.full_time(self.channel, "motor", self._event(1, 1, motor_home=True))

        self.channel.send.assert_awaited_once()
        embed = self.channel.send.call_args.kwargs["embed"]
        self.assertTrue(any("Worst player:" in f.value for f in embed.fields))


if __name__ == "__main__":
    unittest.main()
