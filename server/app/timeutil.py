"""Time helpers and the clock. Every timestamp the app stores is an ISO UTC string with milliseconds and a trailing Z,
the same format as the historical export, so plain string comparison orders them correctly."""
from __future__ import annotations

import datetime as D
import threading
from zoneinfo import ZoneInfo

UTC = D.timezone.utc
CENTRAL = ZoneInfo('America/Chicago')


def parse(s: str) -> D.datetime:
    return D.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(UTC)


def iso(dt: D.datetime) -> str:
    u = dt.astimezone(UTC)
    return u.strftime('%Y-%m-%dT%H:%M:%S.') + f'{u.microsecond // 1000:03d}Z'


def local(dt: D.datetime) -> D.datetime:
    return dt.astimezone(CENTRAL)


def local_iso(dt: D.datetime) -> str:
    return local(dt).isoformat(timespec='seconds')


def local_midnight(dt: D.datetime) -> D.datetime:
    return local(dt).replace(hour=0, minute=0, second=0, microsecond=0)


class RealClock:
    def now(self) -> D.datetime:
        return D.datetime.now(UTC)


class SimClock:
    """Simulated time: sim_now = anchor_sim + (real_now - anchor_real) * speed. Pausing freezes it. Tests use a paused
    clock and `advance`, so they are deterministic."""

    def __init__(self, start: D.datetime, speed: float = 1.0, paused: bool = False, real=None):
        self._real = real or RealClock()
        self._lock = threading.RLock()
        self._anchor_sim = start.astimezone(UTC)
        self._anchor_real = self._real.now()
        self.speed = speed
        self.paused = paused

    def now(self) -> D.datetime:
        with self._lock:
            if self.paused:
                return self._anchor_sim
            return self._anchor_sim + (self._real.now() - self._anchor_real) * self.speed

    def _rebase(self):
        with self._lock:
            self._anchor_sim, self._anchor_real = self.now(), self._real.now()

    def set(self, t: D.datetime):
        with self._lock:
            self._anchor_sim, self._anchor_real = t.astimezone(UTC), self._real.now()

    def advance(self, seconds: float):
        with self._lock:
            self.set(self.now() + D.timedelta(seconds=seconds))

    def set_speed(self, speed: float):
        with self._lock:
            self._rebase(); self.speed = speed

    def pause(self):
        with self._lock:
            self._rebase(); self.paused = True

    def resume(self):
        with self._lock:
            self._anchor_real = self._real.now(); self.paused = False

    def state(self) -> dict:
        return {'now': iso(self.now()), 'now_local': local_iso(self.now()), 'speed': self.speed, 'paused': self.paused}
