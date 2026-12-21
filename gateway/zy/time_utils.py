"""Pacific Time (America/Los_Angeles) quota-day utilities with DST fallback."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone, tzinfo

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


class _USPacificFallbackTZ(tzinfo):
    """Pure-Python US Pacific Time (PST UTC-8 / PDT UTC-7) fallback when tzdata is absent."""

    def _is_dst(self, dt: datetime) -> bool:
        year = dt.year
        # DST starts 2nd Sunday in March at 02:00 local standard time
        mar1 = datetime(year, 3, 1)
        dst_start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=2)
        # DST ends 1st Sunday in November at 02:00 local daylight time (01:00 standard)
        nov1 = datetime(year, 11, 1)
        dst_end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7, hours=1)
        naive = dt.replace(tzinfo=None)
        return dst_start <= naive < dst_end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=-8)
        return timedelta(hours=-7 if self._is_dst(dt) else -8)

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1 if self._is_dst(dt) else 0)

    def tzname(self, dt: datetime | None) -> str:
        if dt is None:
            return "PST"
        return "PDT" if self._is_dst(dt) else "PST"


_FALLBACK_PT = _USPacificFallbackTZ()
BJT_TZ = timezone(timedelta(hours=8))


def bjt_now(ts: float | None = None) -> datetime:
    return datetime.fromtimestamp(time.time() if ts is None else ts, BJT_TZ)


def bjt_date_key(ts: float | None = None) -> str:
    return bjt_now(ts).date().isoformat()


def next_reset_bjt_hm(ts: float | None = None) -> str:
    return next_pt_midnight_dt(ts).astimezone(BJT_TZ).strftime("%H:%M")


def quota_clock(ts: float | None = None) -> dict[str, str | int]:
    """Use one instant for the accounting date, display date and both countdown names."""
    ts = time.time() if ts is None else ts
    remaining = seconds_until_pt_midnight(ts)
    return {"pt_date": pt_date_key(ts), "bjt_date": bjt_date_key(ts),
            "reset_bjt_hm": next_reset_bjt_hm(ts), "reset_in_seconds": remaining,
            "seconds_until_reset": remaining}


def get_pacific_tz() -> tzinfo:
    """Return America/Los_Angeles tzinfo, falling back cleanly if tzdata is missing."""
    if ZoneInfo is not None:
        try:
            return ZoneInfo("America/Los_Angeles")
        except Exception:
            pass
    return _FALLBACK_PT


def pt_now(ts: float | None = None) -> datetime:
    """Return current datetime in US Pacific Time."""
    base = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(base, tz=timezone.utc).astimezone(get_pacific_tz())


def pt_date_key(ts: float | None = None) -> str:
    """Return YYYY-MM-DD quota date key in US Pacific Time (PG reset boundary)."""
    return pt_now(ts).strftime("%Y-%m-%d")


def next_pt_midnight_dt(ts: float | None = None) -> datetime:
    """Return exact next midnight in America/Los_Angeles (handles DST transitions)."""
    now_pt = pt_now(ts)
    tz = get_pacific_tz()
    next_day = (now_pt + timedelta(days=1)).date()
    return datetime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tzinfo=tz)


def next_pt_midnight_ts(ts: float | None = None) -> float:
    """Return Unix timestamp of next Pacific Time midnight."""
    return next_pt_midnight_dt(ts).timestamp()


def seconds_until_pt_midnight(ts: float | None = None) -> int:
    """Return non-negative integer seconds until next Pacific Time midnight."""
    base = time.time() if ts is None else float(ts)
    return max(0, int(next_pt_midnight_ts(base) - base))
