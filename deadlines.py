"""Core deadline logic: parsing Moodle's calendar feed, storing manual
deadlines, and working out which reminders are due. No Discord code here,
so it can be tested on its own."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from icalendar import Calendar, Event

log = logging.getLogger("deadline-bot")

# The bot works in Irish time only (GMT in winter, IST in summer).
IRISH_TZ = ZoneInfo("Europe/Dublin")


def irish_time(dt: datetime, style: str = "F") -> str:
    """Show a moment as Irish time text. Discord's <t:..> tags render in each
    viewer's own timezone, which would be wrong for people abroad.
    style: "F" Fri 18 Dec 2026, 23:59 GMT | "f" 18 Dec 2026, 23:59 GMT | "t" 23:59"""
    local = dt.astimezone(IRISH_TZ)
    if style == "t":
        return f"{local:%H:%M}"
    day = f"{local:%a %d %b %Y}" if style == "F" else f"{local:%d %b %Y}"
    return f"{day}, {local:%H:%M} {local.tzname()}"

# Reminders go out at this time of day, N days before the due date, instead
# of at the due time itself (a 23:59 deadline would otherwise remind at midnight).
REMINDER_AT = time(9, 0)


@dataclass
class Deadline:
    uid: str          # stable id ("moodle:<uid>" or "manual:<n>")
    title: str
    due: datetime     # timezone-aware
    course: str = ""
    source: str = "moodle"  # "moodle" or "manual"

    @property
    def unix(self) -> int:
        return int(self.due.timestamp())


# --------------------------------------------------------------- Moodle feed

def _clean_title(summary: str) -> str:
    # Moodle titles look like "CA2 Report is due" / "Quiz 3 closes"
    return re.sub(r"\s+", " ", summary).strip()


def _to_aware(value: date | datetime, tz: ZoneInfo) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:  # floating time: Moodle exports UTC
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(tz)
    # all-day event: treat as end of that day
    return datetime.combine(value, time(23, 59), tzinfo=tz)


def _exdates(ev, tz: ZoneInfo) -> set[datetime]:
    raw = ev.get("EXDATE")
    items = raw if isinstance(raw, list) else ([raw] if raw is not None else [])
    return {_to_aware(item_dt.dt, tz) for item in items for item_dt in item.dts}


def _occurrences(ev, due: datetime, tz: ZoneInfo) -> tuple[list[datetime], bool]:
    """Due dates of an event: just one, or the expanded RRULE (about the next
    13 months, capped). Returns (dates, is_recurring)."""
    rule_prop = ev.get("RRULE")
    if rule_prop is None:
        return [due], False
    try:
        rule = rrulestr(rule_prop.to_ical().decode(), dtstart=due)
        now = datetime.now(timezone.utc)
        found = rule.between(now - timedelta(days=1), now + timedelta(days=400),
                             inc=True)[:200]
        excluded = _exdates(ev, tz)
        return [o.astimezone(tz) for o in found if o not in excluded], True
    except (ValueError, TypeError, AttributeError):
        return [due], False


def parse_moodle_ical(data: bytes | str, tz: ZoneInfo) -> list[Deadline]:
    """Turn Moodle's iCal export into Deadline objects."""
    cal = Calendar.from_ical(data)
    out: list[Deadline] = []
    for ev in cal.walk("VEVENT"):
        start = ev.get("DTSTART")
        if start is None:
            continue
        due = _to_aware(start.dt, tz)
        title = _clean_title(str(ev.get("SUMMARY", "Untitled")))
        raw_uid = ev.get("UID")
        # Events without a UID must not all collapse into "moodle:None"
        uid = str(raw_uid) if raw_uid else hashlib.sha256(
            f"{title}|{due.isoformat()}".encode()).hexdigest()[:16]
        course = ev.get("CATEGORIES")
        if course is not None:
            # icalendar returns a vCategory object; take the first category
            cats = getattr(course, "cats", None) or [str(course)]
            course = str(cats[0]) if cats else ""
        dates, recurring = _occurrences(ev, due, tz)
        for occurrence in dates:
            out.append(Deadline(
                uid=(f"moodle:{uid}#{occurrence.isoformat()}" if recurring
                     else f"moodle:{uid}"),
                title=title,
                due=occurrence,
                course=str(course or ""),
                source="moodle",
            ))
    return out


def load_exams(path: Path) -> list[dict[str, str]]:
    """Load the exam timetable from its editable JSON file."""
    exams = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(exams, list):
        raise ValueError(f"{path} must contain a JSON list")
    required = {"name", "code", "start", "end", "room"}
    for exam in exams:
        if not isinstance(exam, dict) or not required <= exam.keys():
            raise ValueError(f"Each exam in {path} needs {', '.join(sorted(required))}")
        datetime.strptime(exam["start"], "%Y-%m-%d %H:%M")
    return exams


def deadlines_to_ical(deadlines: list[Deadline]) -> bytes:
    """Export deadlines as an iCalendar attachment."""
    cal = Calendar()
    cal.add("prodid", "-//Le Cyber Sec Deadline Bot//EN")
    cal.add("version", "2.0")
    for deadline in deadlines:
        event = Event()
        event.add("uid", f"{deadline.uid}@deadline-bot")
        event.add("dtstamp", datetime.now(timezone.utc))
        event.add("dtstart", deadline.due)
        event.add("dtend", deadline.due + timedelta(minutes=1))
        event.add("summary", deadline.title)
        description = deadline.course
        if deadline.source:
            description = f"{description} ({deadline.source})" if description else deadline.source
        if description:
            event.add("description", description)
        event.add("transp", "TRANSPARENT")
        cal.add_component(event)
    return cal.to_ical()


# ------------------------------------------------------------- saved state

class Store:
    """Small JSON file holding manual deadlines and which reminders were sent."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {
            "manual": [], "sent": [], "known": {}, "next_id": 1,
            "users": {}, "completed": {}, "snoozed": {},
            "personal_sent": [], "digest_sent": [], "quotes": {},
        }
        self._load()

    def _load(self) -> None:
        """Load the saved state. A corrupt file is set aside and the last
        good backup is used instead of crashing the bot on startup."""
        bak = self.path.with_suffix(".bak")
        for candidate in (self.path, bak):
            if not candidate.exists():
                continue
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("top level is not a JSON object")
            except (OSError, ValueError) as e:
                log.error("Could not read %s (%s)", candidate, e)
                if candidate == self.path:
                    try:
                        candidate.replace(self.path.with_suffix(".corrupt"))
                    except OSError:
                        pass
                continue
            self.data.update(loaded)
            if candidate == bak:
                log.warning("Recovered saved state from %s", bak)
            return

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        if self.path.exists():
            try:
                shutil.copy2(self.path, self.path.with_suffix(".bak"))
            except OSError:
                pass
        tmp.replace(self.path)

    # one-off "already posted" markers
    def unsent(self, key: str) -> bool:
        return key not in self.data["sent"]

    def mark_sent(self, keys: list[str]) -> None:
        sent = set(self.data["sent"])
        sent.update(keys)
        self.data["sent"] = sorted(sent)

    # manual deadlines
    def add_manual(self, title: str, due: datetime, added_by: str,
                   added_by_id: int | None = None) -> Deadline:
        n = self.data["next_id"]
        self.data["next_id"] = n + 1
        self.data["manual"].append({
            "id": n, "title": title, "due": due.isoformat(), "added_by": added_by,
            "added_by_id": added_by_id,
        })
        self.save()
        return Deadline(f"manual:{n}", title, due, "", "manual")

    def get_manual(self, n: int) -> dict | None:
        return next((m for m in self.data["manual"] if m["id"] == n), None)

    def remove_manual(self, n: int) -> bool:
        before = len(self.data["manual"])
        self.data["manual"] = [m for m in self.data["manual"] if m["id"] != n]
        changed = len(self.data["manual"]) != before
        if changed:
            self.save()
        return changed

    def manual_deadlines(self) -> list[Deadline]:
        return [
            Deadline(f"manual:{m['id']}", m["title"],
                     datetime.fromisoformat(m["due"]), "", "manual")
            for m in self.data["manual"]
        ]

    # personal settings and actions
    def user_settings(self, user_id: int) -> dict:
        return self.data["users"].setdefault(str(user_id), {
            "alerts": False, "digest": False, "reminder_days": [7, 1],
        })

    def set_user_alerts(self, user_id: int, enabled: bool,
                        reminder_days: list[int] | None = None) -> None:
        settings = self.user_settings(user_id)
        settings["alerts"] = enabled
        if reminder_days is not None:
            settings["reminder_days"] = sorted(set(reminder_days), reverse=True)
        if not enabled:
            prefix = f"{user_id}|"
            self.data["snoozed"] = {
                key: value for key, value in self.data["snoozed"].items()
                if not key.startswith(prefix)
            }
        self.save()

    def baseline_personal_alerts(self, user_id: int, deadlines: list[Deadline],
                                 now: datetime, at: time = REMINDER_AT) -> None:
        """Mark thresholds that are already behind us as sent, so enabling
        alerts doesn't dump a DM for every deadline inside the window."""
        days = self.user_settings(user_id).get("reminder_days", [7, 1])
        sent = set(self.data["personal_sent"])
        for deadline in deadlines:
            if deadline.due <= now:
                continue
            for day in days:
                if now >= reminder_threshold(deadline.due, day, at):
                    sent.add(_personal_marker(user_id, deadline, day))
        self.data["personal_sent"] = sorted(sent)
        self.save()

    def set_user_digest(self, user_id: int, enabled: bool) -> None:
        self.user_settings(user_id)["digest"] = enabled
        self.save()

    def completed(self, user_id: int, uid: str) -> bool:
        return str(user_id) in self.data["completed"].get(uid, [])

    def mark_completed(self, user_id: int, uid: str) -> None:
        completed = self.data["completed"].setdefault(uid, [])
        if str(user_id) not in completed:
            completed.append(str(user_id))
        self.data["snoozed"].pop(f"{user_id}|{uid}", None)
        self.save()

    def snooze_until(self, user_id: int, uid: str) -> datetime | None:
        value = self.data["snoozed"].get(f"{user_id}|{uid}")
        return datetime.fromisoformat(value) if value else None

    def snooze(self, user_id: int, uid: str, until: datetime) -> None:
        self.user_settings(user_id)
        self.data["snoozed"][f"{user_id}|{uid}"] = until.isoformat()
        self.save()

    def finish_personal_reminder(self, user_id: int, uid: str,
                                 markers: list[str], snoozed: bool) -> None:
        sent = set(self.data["personal_sent"])
        sent.update(markers)
        self.data["personal_sent"] = sorted(sent)
        if snoozed:
            self.data["snoozed"].pop(f"{user_id}|{uid}", None)

    def mark_digest_sent(self, user_id: int, day: date) -> None:
        self.data["digest_sent"].append(f"{user_id}|{day.isoformat()}")

    def add_quote(self, day: date, user_id: int, author: str, text: str) -> bool:
        quotes = self.data["quotes"].setdefault(day.isoformat(), [])
        if any(quote["user_id"] == user_id for quote in quotes):
            return False
        quotes.append({"user_id": user_id, "author": author, "text": text})
        self.save()
        return True

    def quotes_for_day(self, day: date) -> list[dict[str, str | int]]:
        return list(self.data["quotes"].get(day.isoformat(), []))


# ----------------------------------------------------------- reminder logic

def reminder_threshold(due: datetime, days: int, at: time = REMINDER_AT) -> datetime:
    """When the "N days before" reminder becomes due: `at` o'clock, N calendar
    days before the due date."""
    return datetime.combine(due.date() - timedelta(days=days), at,
                            tzinfo=due.tzinfo)


def reminder_key(deadline: Deadline, days: int) -> str:
    return f"{deadline.uid}|{deadline.due.isoformat()}|{days}"


def _personal_marker(user_id: int, deadline: Deadline, days: int) -> str:
    return f"{user_id}|{reminder_key(deadline, days)}"


def personal_reminders_due(
    deadlines: list[Deadline], store: Store, now: datetime,
    at: time = REMINDER_AT,
) -> list[tuple[int, Deadline, list[str], bool]]:
    """Find opted-in users' reminders without marking them sent before delivery."""
    sent = set(store.data["personal_sent"])
    out = []
    for user_text, settings in store.data["users"].items():
        user_id = int(user_text)
        days = settings.get("reminder_days", [7, 1])
        for deadline in sorted(deadlines, key=lambda item: item.due):
            if deadline.due <= now or store.completed(user_id, deadline.uid):
                continue
            snooze = store.snooze_until(user_id, deadline.uid)
            if snooze and now < snooze:
                continue
            if not settings.get("alerts") and not snooze:
                continue

            crossed = [
                _personal_marker(user_id, deadline, day)
                for day in sorted(days, reverse=True)
                if now >= reminder_threshold(deadline.due, day, at)
                and _personal_marker(user_id, deadline, day) not in sent
            ]
            markers = []
            if snooze:
                snooze_marker = (
                    f"snooze|{user_id}|{deadline.uid}|{snooze.isoformat()}"
                )
                if snooze_marker in sent:
                    continue
                markers.append(snooze_marker)
                # This DM covers the regular thresholds too; otherwise the
                # same deadline would be sent again on the next check.
                if settings.get("alerts"):
                    markers.extend(crossed)
            else:
                if not crossed:
                    continue
                markers.extend(crossed)
            out.append((user_id, deadline, markers, bool(snooze)))
    return out


def find_moved(deadlines: list[Deadline], store: Store, now: datetime
               ) -> list[tuple[Deadline, datetime]]:
    """Return (deadline, old_due) for deadlines whose date changed (and that
    are, or were, still in the future), and remember every current due date."""
    moved = []
    known = store.data["known"]
    for d in deadlines:
        old = known.get(d.uid)
        if old is not None:
            old_dt = datetime.fromisoformat(old)
            if old_dt != d.due and (d.due > now or old_dt > now):
                moved.append((d, old_dt))
        known[d.uid] = d.due.isoformat()
    return moved


def pending_reminders(deadlines: list[Deadline], store: Store, now: datetime,
                      reminder_days: list[int], at: time = REMINDER_AT,
                      ) -> list[tuple[Deadline, int, list[str]]]:
    """Return (deadline, days, keys) for reminders that should be posted now.

    A reminder for "N days before" is due from `at` o'clock on that day. If
    the bot was offline and several thresholds passed at once, only one
    message is posted (the closest one). Nothing is marked sent here: call
    store.mark_sent(keys) once the message was really delivered.
    """
    sent = set(store.data["sent"])
    out = []
    for d in sorted(deadlines, key=lambda x: x.due):
        if d.due <= now:
            continue
        crossed = [n for n in sorted(set(reminder_days), reverse=True)
                   if now >= reminder_threshold(d.due, n, at)
                   and reminder_key(d, n) not in sent]
        if crossed:
            out.append((d, min(crossed), [reminder_key(d, n) for n in crossed]))
    return out


def due_reminders(deadlines: list[Deadline], store: Store, now: datetime,
                  reminder_days: list[int], at: time = REMINDER_AT,
                  ) -> list[tuple[Deadline, int]]:
    """Like pending_reminders, but marks everything sent straight away."""
    items = pending_reminders(deadlines, store, now, reminder_days, at)
    for _, _, keys in items:
        store.mark_sent(keys)
    return [(d, days) for d, days, _ in items]


def _marker_time(marker: str, index: int, tz: tzinfo | None) -> datetime | None:
    """Parse the date inside a stored marker. Date-only markers (quotes) come
    back naive, so give them the cutoff's timezone. None if unreadable."""
    try:
        value = datetime.fromisoformat(marker.split("|")[index])
    except (ValueError, IndexError):
        return None
    return value if value.tzinfo else value.replace(tzinfo=tz)


def prune(store: Store, now: datetime, keep_days: int = 30) -> None:
    """Forget manual deadlines and sent-markers that are long past."""
    cutoff = now - timedelta(days=keep_days)

    def fresh(marker: str, index: int) -> bool:
        # Keep markers we can't read rather than risk re-sending something
        when = _marker_time(marker, index, cutoff.tzinfo)
        return when is None or when > cutoff

    store.data["manual"] = [m for m in store.data["manual"]
                            if datetime.fromisoformat(m["due"]) > cutoff]
    store.data["known"] = {k: v for k, v in store.data["known"].items()
                           if datetime.fromisoformat(v) > cutoff}
    store.data["sent"] = [s for s in store.data["sent"] if fresh(s, 1)]
    store.data["personal_sent"] = [
        marker for marker in store.data["personal_sent"]
        if fresh(marker, 3 if marker.startswith("snooze|") else 2)
    ]
    store.data["digest_sent"] = [
        marker for marker in store.data["digest_sent"]
        if date.fromisoformat(marker.split("|")[1]) > cutoff.date()
    ]
    store.data["quotes"] = {
        day: quotes for day, quotes in store.data["quotes"].items()
        if date.fromisoformat(day) > cutoff.date()
    }


# ------------------------------------------------------------ date parsing

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def parse_due(date_text: str, time_text: str | None, tz: ZoneInfo,
              now: datetime | None = None) -> datetime:
    """Accept 12/12/2026, 12-12-2026, 2026-12-12, 12/12/26, 12/12 (next one),
    today, tomorrow, a weekday name (next one, e.g. "fri"), plus an optional
    time like 17:00, 5pm or 5:30pm (default 23:59)."""
    now = now or datetime.now(tz)
    today = now.astimezone(tz).date()
    text = date_text.strip().lower()
    d = None
    if text in ("today", "tonight"):
        d = today
    elif text in ("tomorrow", "tmrw", "tmr"):
        d = today + timedelta(days=1)
    elif text[:3] in WEEKDAYS and text.isalpha():
        ahead = (WEEKDAYS.index(text[:3]) - today.weekday()) % 7 or 7
        d = today + timedelta(days=ahead)
    else:
        for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%d.%m.%Y"):
            try:
                d = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                continue
        else:
            for fmt in ("%d/%m", "%d-%m", "%d.%m"):
                try:
                    dm = datetime.strptime(text, fmt)
                except ValueError:
                    continue
                d = date(today.year, dm.month, dm.day)
                if d < today:
                    d = date(today.year + 1, dm.month, dm.day)
                break
    if d is None:
        raise ValueError("Date should look like 12/12/2026, 12/12, tomorrow or fri")
    t = time(23, 59)
    if time_text:
        tt = time_text.strip().lower().replace(" ", "").replace(".", ":")
        for fmt in ("%H:%M", "%I:%M%p", "%I%p", "%H"):
            try:
                t = datetime.strptime(tt, fmt).time()
                break
            except ValueError:
                continue
        else:
            raise ValueError("Time should look like 17:00 or 5pm")
    return datetime.combine(d, t, tzinfo=tz)
