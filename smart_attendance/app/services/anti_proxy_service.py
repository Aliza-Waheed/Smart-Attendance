"""
Anti-proxy protection helpers:
  - Impossible-travel / suspicious GPS teleportation detection
  - Per-student attendance submission rate limiting
  - Device metadata sanitization (never relies on IP address as classroom proof)
"""

import threading
import time
from collections import deque
from datetime import timedelta

from app.models import AttendanceRecord, utc_now
from app.services.geofence_service import calculate_distance_meters

# Thresholds for impossible-travel detection: > 500m jump at > 45 m/s (~162 km/h)
IMPOSSIBLE_TRAVEL_MIN_DISTANCE_M = 500.0
IMPOSSIBLE_TRAVEL_MAX_SPEED_MPS = 45.0
IMPOSSIBLE_TRAVEL_LOOKBACK_MINUTES = 30


class AttendanceRateLimiter:
    """Sliding-window rate limiter on attendance submission attempts per student."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempts: dict[int, deque[float]] = {}

    def check_and_record(
        self, student_id: int, max_attempts: int = 12, window_seconds: int = 300
    ) -> tuple[bool, int]:
        """Return (is_blocked, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._attempts.setdefault(student_id, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= max_attempts:
                retry_after = max(1, int(dq[0] + window_seconds - now))
                return True, retry_after
            dq.append(now)
            return False, 0

    def clear_all(self) -> None:
        with self._lock:
            self._attempts.clear()


attendance_rate_limiter = AttendanceRateLimiter()


def extract_device_summary(user_agent: str | None) -> str:
    """Return a clean, bounded device/browser label for audit logs."""
    ua = (user_agent or "").strip()
    if not ua:
        return "Unknown Device"
    return ua[:250]


def check_impossible_travel(
    student_id: int, latitude: float | None, longitude: float | None
) -> tuple[bool, str]:
    """
    Compare current GPS coordinates against the student's most recent verified
    GPS-tagged attendance record within the lookback window.
    Returns (is_suspicious, detail_message).
    """
    if latitude is None or longitude is None:
        return False, ""

    now = utc_now()
    cutoff = now - timedelta(minutes=IMPOSSIBLE_TRAVEL_LOOKBACK_MINUTES)

    last_rec = (
        AttendanceRecord.query.filter(
            AttendanceRecord.student_id == student_id,
            AttendanceRecord.latitude.isnot(None),
            AttendanceRecord.longitude.isnot(None),
            AttendanceRecord.marked_at >= cutoff,
        )
        .order_by(AttendanceRecord.marked_at.desc())
        .first()
    )

    if last_rec is None or last_rec.latitude is None or last_rec.longitude is None:
        return False, ""

    elapsed_sec = max(1.0, (now - last_rec.marked_at).total_seconds())
    dist_m = calculate_distance_meters(last_rec.latitude, last_rec.longitude, latitude, longitude)
    speed_mps = dist_m / elapsed_sec

    if dist_m >= IMPOSSIBLE_TRAVEL_MIN_DISTANCE_M and speed_mps > IMPOSSIBLE_TRAVEL_MAX_SPEED_MPS:
        kmh = round(speed_mps * 3.6, 1)
        return (
            True,
            (
                f"Suspicious location jump detected (impossible travel: moved {round(dist_m, 1)}m "
                f"in {int(elapsed_sec)}s, ~{kmh} km/h). Attendance rejected and flagged for review."
            ),
        )

    return False, ""
