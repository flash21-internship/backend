"""Bound failed and in-flight password checks in a single worker."""

from collections import deque
from dataclasses import dataclass
from math import ceil
from threading import Lock

WINDOW_SECONDS = 60
PER_USERNAME = 5
PER_PEER = 30
TOTAL = 120


class LoginLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


@dataclass(frozen=True, eq=False)
class Attempt:
    username: str
    peer: str
    expires: float


class LoginLimits:
    def __init__(self, clock):
        self._clock = clock
        self._lock = Lock()
        self._attempts: deque[Attempt] = deque()

    def reserve(self, username: str, peer: str) -> Attempt:
        # Reserve before Argon2 so concurrent submissions count towards the limit.
        with self._lock:
            now = self._clock()
            pending = self._attempts
            while pending and pending[0].expires <= now:
                pending.popleft()
            limits = (
                (TOTAL, pending),
                (PER_PEER, [a for a in pending if a.peer == peer]),
                (PER_USERNAME, [a for a in pending if a.username == username]),
            )
            retry = max(
                (items[0].expires for limit, items in limits if len(items) >= limit),
                default=now,
            )
            if retry > now:
                raise LoginLimited(ceil(retry - now))
            attempt = Attempt(username, peer, now + WINDOW_SECONDS)
            pending.append(attempt)
            return attempt

    def release(self, attempt: Attempt) -> None:
        with self._lock:
            if attempt in self._attempts:
                self._attempts.remove(attempt)
