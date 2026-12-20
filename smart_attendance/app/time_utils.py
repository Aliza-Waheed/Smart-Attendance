"""
Timezone utilities for Pakistan Standard Time (Asia/Karachi, UTC+5).

Storage convention:
- Datetimes are stored in SQLite as timezone-naive UTC (`utc_now()`) so ordering,
  session expiry comparisons (`expires_at >= now`), and database queries remain
  consistent and immune to mixed naive/aware TypeErrors.
- All user-facing UI displays, API timestamps, CSV exports, and date-range report
  filters convert transparently to/from `Asia/Karachi` (PKT, UTC+5).
"""

from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    PKT_TZ = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    PKT_TZ = timezone(timedelta(hours=5), name="PKT")


def utc_now() -> datetime:
    """Return timezone-naive UTC datetime for consistent SQLite storage & expiry math."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def pkt_now() -> datetime:
    """Return current timezone-aware datetime in Asia/Karachi (PKT, UTC+5)."""
    return datetime.now(PKT_TZ)


def to_pkt(dt: Optional[datetime]) -> Optional[datetime]:
    """Convert a naive UTC (or aware) datetime to Asia/Karachi (PKT, UTC+5)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(PKT_TZ)


def format_pkt(dt: Optional[datetime], fmt: str = "%Y-%m-%d %H:%M:%S PKT") -> str:
    """Format a UTC datetime string in Pakistan Standard Time."""
    pkt_dt = to_pkt(dt)
    if pkt_dt is None:
        return "—"
    return pkt_dt.strftime(fmt)


def pkt_date_to_utc_range(date_str: str) -> Optional[Tuple[datetime, datetime]]:
    """
    Convert a Pakistan local calendar date ('YYYY-MM-DD') into exact naive UTC
    [start_utc, end_utc) bounds for SQLite range queries.
    """
    try:
        local_day = datetime.strptime(date_str.strip(), "%Y-%m-%d")
    except (ValueError, AttributeError):
        return None

    start_pkt = local_day.replace(tzinfo=PKT_TZ)
    end_pkt = (local_day + timedelta(days=1)).replace(tzinfo=PKT_TZ)
    start_utc = start_pkt.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end_pkt.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, end_utc
