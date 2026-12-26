"""Simulated clock: copy-adapted from swarm-sim/harness/main_run.py (proven).

SimDateTime is rebound into every already-imported app.* module whose
``datetime`` attribute is the real datetime class. The runner asserts a
second install finds 0 escapes. Persona-local time is a pinned fixed offset
(synthetic personas; DST is a fault-injection parameter, not tzdata).
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time as dtime, timedelta, timezone

UTC = timezone.utc
RealDT = datetime
SIM = {"now": datetime(2027, 1, 4, 8, 0, tzinfo=UTC)}
OFFSET = {"hours": -8}  # persona-local offset, set per persona at boot


class SimDateTime(RealDT):
    @classmethod
    def now(cls, tz=None):
        n = SIM["now"]
        return n.astimezone(tz) if tz else n.replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return SIM["now"].replace(tzinfo=None)

    @classmethod
    def today(cls):
        return SIM["now"].replace(tzinfo=None)


def install_clock() -> int:
    n = 0
    for name, mod in list(sys.modules.items()):
        if mod and (name == "app" or name.startswith("app.")) \
                and getattr(mod, "datetime", None) is RealDT:
            mod.datetime = SimDateTime
            n += 1
    return n


def tz() -> timezone:
    return timezone(timedelta(hours=OFFSET["hours"]))


def sim_now() -> datetime:
    return SIM["now"]


def sim_local() -> datetime:
    return SIM["now"].astimezone(tz())


def set_time(utc_dt: datetime) -> None:
    if utc_dt < SIM["now"]:
        raise AssertionError(f"clock would move backwards: {utc_dt} < {SIM['now']}")
    SIM["now"] = utc_dt


def reset(start_utc: datetime, offset_hours: int) -> None:
    SIM["now"] = start_utc
    OFFSET["hours"] = offset_hours


def local_dt(d: date, hh: int, mm: int = 0) -> datetime:
    """Aware UTC for a persona-local wall time."""
    return datetime.combine(d, dtime(hh, mm), tzinfo=tz()).astimezone(UTC)


def iso_local(dt_utc: datetime) -> str:
    return dt_utc.astimezone(tz()).isoformat()


def naive_utc(dt_utc: datetime) -> datetime:
    return dt_utc.astimezone(UTC).replace(tzinfo=None)
