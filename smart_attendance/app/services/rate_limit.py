"""
In-memory sliding-window login rate limiter to defend against brute-force attacks.
Tracks failed attempts per (IP, normalized identifier) and per IP.
"""

from collections import deque
import threading
import time
from typing import Deque, Dict, Tuple


class LoginRateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._account_attempts: Dict[Tuple[str, str], Deque[float]] = {}
        self._ip_attempts: Dict[str, Deque[float]] = {}

    def _prune(self, dq: Deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def check_blocked(
        self,
        ip: str,
        identifier: str,
        max_attempts: int = 5,
        window_seconds: int = 300,
        ip_max_attempts: int = 20,
    ) -> Tuple[bool, int]:
        """Return (is_blocked, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (ip or "unknown", (identifier or "").strip().lower())
        ip_key = ip or "unknown"

        with self._lock:
            acct_dq = self._account_attempts.get(key)
            if acct_dq is not None:
                self._prune(acct_dq, cutoff)
                if len(acct_dq) >= max_attempts:
                    retry_after = max(1, int(acct_dq[0] + window_seconds - now))
                    return True, retry_after

            ip_dq = self._ip_attempts.get(ip_key)
            if ip_dq is not None:
                self._prune(ip_dq, cutoff)
                if len(ip_dq) >= ip_max_attempts:
                    retry_after = max(1, int(ip_dq[0] + window_seconds - now))
                    return True, retry_after

        return False, 0

    def record_failure(self, ip: str, identifier: str) -> None:
        now = time.monotonic()
        key = (ip or "unknown", (identifier or "").strip().lower())
        ip_key = ip or "unknown"
        with self._lock:
            self._account_attempts.setdefault(key, deque()).append(now)
            self._ip_attempts.setdefault(ip_key, deque()).append(now)

    def reset_account(self, ip: str, identifier: str) -> None:
        key = (ip or "unknown", (identifier or "").strip().lower())
        with self._lock:
            self._account_attempts.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._account_attempts.clear()
            self._ip_attempts.clear()


login_rate_limiter = LoginRateLimiter()
