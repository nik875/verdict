"""Calendar time for Later blocks. The phone shows Chris's busy times (from freeBusy) and a suggested slot; the server
checks the slot he picks. Working hours are 9:00-18:00 Central on weekdays, slots start on the quarter hour."""
from __future__ import annotations

import datetime as D

from .timeutil import iso, local, parse

DAY_START, DAY_END = 9, 18
STEP = D.timedelta(minutes=15)
HORIZON_D = 7


def busy(google, start: D.datetime, end: D.datetime) -> list[dict]:
    if not google:
        return []
    r = google.calendar_freebusy(iso(start), iso(end))
    return r['calendars']['primary']['busy']


def _next_quarter(t: D.datetime) -> D.datetime:
    t = t.replace(second=0, microsecond=0)
    return t + D.timedelta(minutes=(15 - t.minute % 15) % 15)


def suggest(google, card: dict | None, now: D.datetime, minutes: int = 30) -> dict:
    """The first free slot of `minutes` in working hours, at least 15 minutes from now."""
    length = D.timedelta(minutes=minutes)
    blocks = [(parse(b['start']), parse(b['end'])) for b in busy(google, now, now + D.timedelta(days=HORIZON_D))]
    t = _next_quarter(now + STEP)
    end = now + D.timedelta(days=HORIZON_D)
    while t < end:
        lt = local(t)
        day_start = lt.replace(hour=DAY_START, minute=0)
        day_end = lt.replace(hour=DAY_END, minute=0)
        if lt.weekday() >= 5 or lt >= day_end or lt + length > day_end:
            t = (day_start + D.timedelta(days=1)).astimezone(D.timezone.utc)
            continue
        if lt < day_start:
            t = day_start.astimezone(D.timezone.utc)
            continue
        clash = next((e for s, e in blocks if s < t + length and e > t), None)
        if clash is None:
            return {'start': iso(t), 'end': iso(t + length)}
        t = _next_quarter(clash)
    t = _next_quarter(now + STEP)   # a full week: fall back to the next quarter hour
    return {'start': iso(t), 'end': iso(t + length)}


def conflicts(google, start: D.datetime, end: D.datetime) -> list[dict]:
    return busy(google, start, end)
