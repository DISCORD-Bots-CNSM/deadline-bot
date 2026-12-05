"""Core deadline logic: parsing Moodle's calendar feed, storing manual
deadlines, and working out which reminders are due. No Discord code here,
so it can be tested on its own."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from icalendar import Calendar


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


def parse_moodle_ical(data: bytes | str, tz: ZoneInfo) -> list[Deadline]:
    """Turn Moodle's iCal export into Deadline objects."""
    cal = Calendar.from_ical(data)
    out: list[Deadline] = []
    for ev in cal.walk("VEVENT"):
        start = ev.get("DTSTART")
        if start is None:
            continue
        due = start.dt
        if isinstance(due, date) and not isinstance(due, datetime):
            # all-day event: treat as end of that day
            due = datetime.combine(due, time(23, 59), tzinfo=tz)
        elif due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        course = ev.get("CATEGORIES")
        if course is not None:
            # icalendar returns a vCategory object; take the first category
            cats = getattr(course, "cats", None) or [str(course)]
            course = str(cats[0]) if cats else ""
        out.append(Deadline(
            uid=f"moodle:{ev.get('UID')}",
            title=_clean_title(str(ev.get("SUMMARY", "Untitled"))),
            due=due.astimezone(tz),
            course=str(course or ""),
            source="moodle",
        ))
    return out


# ------------------------------------------------------------- saved state

class Store:
    """Small JSON file holding manual deadlines and which reminders were sent."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {"manual": [], "sent": [], "known": {}, "next_id": 1}
        if path.exists():
            self.data.update(json.loads(path.read_text(encoding="utf-8")))

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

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


# ----------------------------------------------------------- reminder logic

def find_moved(deadlines: list[Deadline], store: Store, now: datetime
               ) -> list[tuple[Deadline, datetime]]:
    """Return (deadline, old_due) for future deadlines whose date changed,
    and remember the current due date of every deadline."""
    moved = []
    known = store.data["known"]
    for d in deadlines:
        old = known.get(d.uid)
        if old is not None:
            old_dt = datetime.fromisoformat(old)
            if old_dt != d.due and d.due > now:
                moved.append((d, old_dt))
        known[d.uid] = d.due.isoformat()
    return moved


def due_reminders(deadlines: list[Deadline], store: Store, now: datetime,
                  reminder_days: list[int]) -> list[tuple[Deadline, int]]:
    """Return (deadline, days) for reminders that should be posted now.

    A reminder for "N days before" fires once the deadline is N days or less
    away. If the bot was offline and several thresholds passed at once,
    only one message is posted (the closest one) but all are marked sent.
    """
    sent = set(store.data["sent"])
    out = []
    for d in sorted(deadlines, key=lambda x: x.due):
        if d.due <= now:
            continue
        crossed = [n for n in sorted(reminder_days, reverse=True)
                   if now >= d.due - timedelta(days=n)
                   and f"{d.uid}|{d.due.isoformat()}|{n}" not in sent]
        if not crossed:
            continue
        for n in crossed:
            sent.add(f"{d.uid}|{d.due.isoformat()}|{n}")
        out.append((d, min(crossed)))
    store.data["sent"] = sorted(sent)
    return out


def prune(store: Store, now: datetime, keep_days: int = 30) -> None:
    """Forget manual deadlines and sent-markers that are long past."""
    cutoff = now - timedelta(days=keep_days)
    store.data["manual"] = [m for m in store.data["manual"]
                            if datetime.fromisoformat(m["due"]) > cutoff]
    store.data["known"] = {k: v for k, v in store.data["known"].items()
                           if datetime.fromisoformat(v) > cutoff}
    store.data["sent"] = [s for s in store.data["sent"]
                          if datetime.fromisoformat(s.split("|")[1]) > cutoff]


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
