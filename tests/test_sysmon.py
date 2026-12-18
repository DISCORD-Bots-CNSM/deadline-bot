import unittest

import sysmon


def snap(**over):
    base = {
        "cpu": 10.0, "cores": 4, "load1": 0.5, "load_per_core": 0.125,
        "mem_pct": 40.0, "mem_used": 1, "mem_total": 2,
        "disk_pct": 50.0, "disk_used": 1, "disk_total": 2,
        "boot": 0.0, "pools": [], "alerts": [], "truenas": None,
    }
    base.update(over)
    return base


class FormatTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(sysmon.fmt_duration(20), "20s")
        self.assertEqual(sysmon.fmt_duration(3700), "1h 1m")
        self.assertEqual(sysmon.fmt_duration(4_000_000), "46d 7h")

    def test_bar_clamps(self):
        self.assertEqual(sysmon.bar(150), "█" * 10)
        self.assertEqual(sysmon.bar(-5), "░" * 10)

    def test_cooked(self):
        self.assertFalse(sysmon.is_cooked(snap()))
        self.assertTrue(sysmon.is_cooked(snap(cpu=95)))
        self.assertTrue(sysmon.is_cooked(snap(load_per_core=2.0)))


class SpeedTests(unittest.TestCase):
    def test_mbps(self):
        self.assertEqual(sysmon.mbps(12_500_000, 1.0), 100.0)
        self.assertEqual(sysmon.mbps(1000, 0), 0.0)


class ProblemTests(unittest.TestCase):
    def test_healthy_has_no_problems(self):
        self.assertEqual(sysmon.find_problems(snap()), {})

    def test_full_disk_and_ram(self):
        problems = sysmon.find_problems(snap(disk_pct=95, mem_pct=99))
        self.assertEqual(set(problems), {"disk", "mem"})

    def test_degraded_pool_and_alerts(self):
        problems = sysmon.find_problems(snap(
            truenas="ok",
            pools=[{"name": "tank", "status": "DEGRADED", "healthy": False},
                   {"name": "fast", "status": "ONLINE", "healthy": True}],
            alerts=[{"key": "tn:1", "level": "CRITICAL", "text": "x" * 500}]))
        self.assertEqual(set(problems), {"pool:tank", "tn:1"})
        self.assertLessEqual(len(problems["tn:1"]), 340)

    def test_unreachable_api_is_a_problem(self):
        self.assertIn("truenas", sysmon.find_problems(snap(truenas="ClientError")))

    def test_diff_reports_new_once_and_resolved(self):
        new, resolved = sysmon.diff_problems({}, {"disk": "full"})
        self.assertEqual((new, resolved), (["full"], []))
        new, resolved = sysmon.diff_problems({"disk": "full"}, {"disk": "full"})
        self.assertEqual((new, resolved), ([], []))
        new, resolved = sysmon.diff_problems({"disk": "full"}, {})
        self.assertEqual((new, resolved), ([], ["full"]))


class LiveTests(unittest.TestCase):
    def test_local_snapshot_runs(self):
        s = sysmon.local_snapshot()
        self.assertGreaterEqual(s["cores"], 1)
        self.assertIn("mem_pct", s)


class CruisingTests(unittest.TestCase):
    def test_lines_are_short_and_flight_themed(self):
        self.assertGreaterEqual(len(sysmon.CRUISING_LINES), 1)
        for line in sysmon.CRUISING_LINES:
            self.assertTrue(line.startswith("✈️"))
            self.assertLess(len(line), 100)


if __name__ == "__main__":
    unittest.main()
