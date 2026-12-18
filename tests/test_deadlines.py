import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from icalendar import Calendar

from zoneinfo import ZoneInfo

from deadlines import (Deadline, Store, deadlines_to_ical, due_reminders,
                       find_moved, irish_time, load_exams, parse_moodle_ical,
                       pending_reminders, personal_reminders_due, prune)

DUBLIN = ZoneInfo("Europe/Dublin")


class StoreFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data.json")
        self.now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        self.deadline = Deadline(
            "moodle:assignment-1", "Assignment", self.now + timedelta(days=6))

    def tearDown(self):
        self.temp.cleanup()

    def test_existing_store_gets_new_settings_defaults(self):
        path = Path(self.temp.name) / "old.json"
        path.write_text(json.dumps({"manual": [], "sent": [], "known": {}, "next_id": 1}))
        store = Store(path)

        self.assertFalse(store.user_settings(42)["alerts"])
        self.assertEqual(store.user_settings(42)["reminder_days"], [7, 1])

    def test_quote_submissions_are_one_per_user_per_day_and_persist(self):
        day = self.now.date()

        self.assertTrue(self.store.add_quote(day, 42, "Alex", "Stay curious"))
        self.assertFalse(self.store.add_quote(day, 42, "Alex", "Second quote"))
        self.assertTrue(self.store.add_quote(day, 43, "Sam", "Keep going"))
        self.assertTrue(self.store.add_quote(day + timedelta(days=1), 42,
                                             "Alex", "New day"))

        quotes = self.store.quotes_for_day(day)
        self.assertEqual([quote["text"] for quote in quotes],
                         ["Stay curious", "Keep going"])
        reloaded = Store(self.store.path)
        self.assertEqual(reloaded.quotes_for_day(day), quotes)

    def test_personal_alert_is_one_shot_until_due_changes(self):
        self.store.set_user_alerts(42, True, [7, 1])

        due = personal_reminders_due([self.deadline], self.store, self.now)
        self.assertEqual(len(due), 1)
        user_id, deadline, markers, snoozed = due[0]
        self.assertEqual((user_id, deadline.uid, snoozed), (42, self.deadline.uid, False))
        self.store.finish_personal_reminder(user_id, deadline.uid, markers, snoozed)
        self.assertEqual(personal_reminders_due([self.deadline], self.store, self.now), [])

    def test_done_is_personal_and_suppresses_reminders(self):
        self.store.set_user_alerts(42, True)
        self.store.set_user_alerts(43, True)
        self.store.mark_completed(42, self.deadline.uid)

        due = personal_reminders_due([self.deadline], self.store, self.now)
        self.assertEqual([item[0] for item in due], [43])

    def test_snooze_works_without_enabling_all_personal_alerts(self):
        until = self.now + timedelta(days=1)
        self.store.snooze(42, self.deadline.uid, until)

        self.assertEqual(personal_reminders_due(
            [self.deadline], self.store, self.now), [])
        due = personal_reminders_due(
            [self.deadline], self.store, until + timedelta(minutes=1))
        self.assertEqual(len(due), 1)
        self.assertTrue(due[0][3])

    def test_disabling_alerts_cancels_pending_snooze(self):
        self.store.snooze(42, self.deadline.uid, self.now + timedelta(days=1))
        self.store.set_user_alerts(42, False)

        due = personal_reminders_due(
            [self.deadline], self.store, self.now + timedelta(days=2))

        self.assertEqual(due, [])

    def test_ical_contains_timezone_aware_deadline(self):
        data = deadlines_to_ical([self.deadline])
        events = Calendar.from_ical(data).walk("VEVENT")

        self.assertEqual(len(events), 1)
        self.assertEqual(str(events[0].get("SUMMARY")), "Assignment")
        self.assertEqual(events[0].get("DTSTART").dt, self.deadline.due)

    def test_prune_removes_old_personal_markers_and_digests(self):
        old_due = self.now - timedelta(days=31)
        self.store.data["personal_sent"] = [
            f"42|{self.deadline.uid}|{old_due.isoformat()}|7",
            f"snooze|42|{self.deadline.uid}|{old_due.isoformat()}",
        ]
        self.store.data["digest_sent"] = ["42|2026-10-01"]

        prune(self.store, self.now)

        self.assertEqual(self.store.data["personal_sent"], [])
        self.assertEqual(self.store.data["digest_sent"], [])


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data.json")
        self.now = datetime(2026, 12, 1, 12, tzinfo=DUBLIN)

    def tearDown(self):
        self.temp.cleanup()

    def test_prune_handles_date_only_quote_markers(self):
        self.store.data["sent"] = [
            "quote-prompt|2026-11-30|v1", "quote-post|2026-09-01|v1"]
        prune(self.store, self.now)  # used to raise TypeError (naive vs aware)
        self.assertEqual(self.store.data["sent"], ["quote-prompt|2026-11-30|v1"])

    def test_irish_time_text_ignores_input_timezone(self):
        winter = datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)
        summer = datetime(2026, 7, 1, 22, 30, tzinfo=timezone.utc)  # 23:30 IST
        self.assertEqual(irish_time(winter), "Fri 18 Dec 2026, 23:59 GMT")
        self.assertEqual(irish_time(summer, "f"), "01 Jul 2026, 23:30 IST")
        self.assertEqual(irish_time(summer, "t"), "23:30")

    def test_prune_keeps_unreadable_markers(self):
        self.store.data["sent"] = ["weird"]
        prune(self.store, self.now)
        self.assertEqual(self.store.data["sent"], ["weird"])

    def test_reminder_fires_at_reminder_time_not_due_time(self):
        due = datetime(2026, 12, 8, 23, 59, tzinfo=DUBLIN)
        d = Deadline("manual:1", "Lab", due)
        early = datetime(2026, 12, 1, 8, 59, tzinfo=DUBLIN)
        on_time = datetime(2026, 12, 1, 9, 0, tzinfo=DUBLIN)
        self.assertEqual(pending_reminders([d], self.store, early, [7]), [])
        self.assertEqual(len(pending_reminders([d], self.store, on_time, [7])), 1)

    def test_pending_reminders_do_not_mark_until_told(self):
        d = Deadline("manual:1", "Lab", self.now + timedelta(days=3))
        first = pending_reminders([d], self.store, self.now, [7, 1])
        again = pending_reminders([d], self.store, self.now, [7, 1])
        self.assertEqual(len(first), 1)
        self.assertEqual(len(again), 1)  # delivery failed: still pending
        self.store.mark_sent(first[0][2])
        self.assertEqual(pending_reminders([d], self.store, self.now, [7, 1]), [])

    def test_due_reminders_marks_sent(self):
        d = Deadline("manual:1", "Lab", self.now + timedelta(days=3))
        self.assertEqual(len(due_reminders([d], self.store, self.now, [7])), 1)
        self.assertEqual(due_reminders([d], self.store, self.now, [7]), [])

    def test_baseline_skips_thresholds_already_passed(self):
        d = Deadline("manual:1", "Lab", self.now + timedelta(days=3))
        self.store.set_user_alerts(42, True, [7, 1])
        self.store.baseline_personal_alerts(42, [d], self.now)
        self.assertEqual(personal_reminders_due([d], self.store, self.now), [])
        later = d.due - timedelta(hours=10)  # the 1-day reminder is still ahead
        self.assertEqual(len(personal_reminders_due([d], self.store, later)), 1)

    def test_snooze_dm_also_covers_regular_thresholds(self):
        d = Deadline("manual:1", "Lab", self.now + timedelta(days=3))
        self.store.set_user_alerts(42, True, [7])
        self.store.snooze(42, d.uid, self.now - timedelta(minutes=1))
        due = personal_reminders_due([d], self.store, self.now)
        self.assertEqual(len(due), 1)
        user_id, deadline, markers, snoozed = due[0]
        self.store.finish_personal_reminder(user_id, deadline.uid, markers, snoozed)
        self.assertEqual(personal_reminders_due([d], self.store, self.now), [])

    def test_move_to_the_past_is_reported(self):
        d = Deadline("manual:1", "Lab", self.now + timedelta(days=2))
        find_moved([d], self.store, self.now)
        d.due = self.now - timedelta(hours=1)
        moved = find_moved([d], self.store, self.now)
        self.assertEqual(len(moved), 1)

    def _ical(self, body: str) -> bytes:
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
                f"{body}END:VCALENDAR\r\n").encode()

    def test_events_without_uid_get_distinct_ids(self):
        body = ("BEGIN:VEVENT\r\nDTSTART:20261210T170000Z\r\nSUMMARY:A\r\nEND:VEVENT\r\n"
                "BEGIN:VEVENT\r\nDTSTART:20261211T170000Z\r\nSUMMARY:B\r\nEND:VEVENT\r\n")
        out = parse_moodle_ical(self._ical(body), DUBLIN)
        self.assertEqual(len({d.uid for d in out}), 2)
        self.assertNotIn("moodle:None", {d.uid for d in out})

    def test_recurring_events_are_expanded(self):
        start = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y%m%dT120000Z")
        body = ("BEGIN:VEVENT\r\nUID:rec\r\nSUMMARY:Weekly quiz\r\n"
                f"DTSTART:{start}\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT\r\n")
        out = parse_moodle_ical(self._ical(body), DUBLIN)
        self.assertEqual(len(out), 3)
        self.assertEqual(len({d.uid for d in out}), 3)
        self.assertEqual(out[1].due - out[0].due, timedelta(days=7))

    def test_corrupt_store_falls_back_to_backup_then_defaults(self):
        path = Path(self.temp.name) / "data.json"
        self.store.add_manual("Lab", self.now + timedelta(days=2), "me")
        self.store.add_manual("Lab 2", self.now + timedelta(days=3), "me")  # creates .bak
        path.write_text("{ not json")
        recovered = Store(path)
        self.assertEqual(len(recovered.data["manual"]), 1)
        self.assertTrue(path.with_suffix(".corrupt").exists())
        path.with_suffix(".bak").write_text("also broken")
        path.write_text("[]")
        self.assertEqual(Store(path).data["manual"], [])


class ExamConfigTests(unittest.TestCase):
    def test_exam_json_loads_all_entries(self):
        path = Path(__file__).resolve().parents[1] / "exams.json"

        exams = load_exams(path)

        self.assertEqual(len(exams), 5)
        self.assertEqual(exams[0]["code"], "CRYP 08004")

    def test_exam_json_rejects_bad_start_format(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "exams.json"
            path.write_text(json.dumps([{
                "name": "Exam", "code": "X", "start": "tomorrow",
                "end": "10:00", "room": "Room 1",
            }]))

            with self.assertRaises(ValueError):
                load_exams(path)


if __name__ == "__main__":
    unittest.main()
