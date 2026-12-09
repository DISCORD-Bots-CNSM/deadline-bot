import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from icalendar import Calendar

from deadlines import (Deadline, Store, deadlines_to_ical, load_exams,
                       personal_reminders_due, prune)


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
