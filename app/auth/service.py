"""Authentication policy shared by PostgreSQL and local development."""

import os
from dataclasses import dataclass, replace
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from pydantic import TypeAdapter

from app.auth.limits import LoginLimited, LoginLimits
from app.auth.models import (
    IDLE_SECONDS,
    MAX_SESSIONS,
    SESSION_SECONDS,
    Account,
    Session,
    token_digest,
)
from app.auth.postgres import PostgresStore

_hasher = PasswordHasher()
# Bound the memory used by concurrent Argon2 verifications.
_verifiers = BoundedSemaphore(2)


@dataclass(frozen=True)
class MemorySession(Session):
    expires_at: float
    idle_until: float

    def expired(self, now: float) -> bool:
        return now >= min(self.expires_at, self.idle_until)


class MemoryStore:
    def __init__(
        self,
        accounts: list[Account],
        clock: Callable[[], float] = monotonic,
    ):
        self.accounts = {a.username: a for a in accounts}
        if len(self.accounts) != len(accounts) or len(
            {a.user_id for a in accounts}
        ) != len(accounts):
            raise ValueError("Duplicate username or user_id")
        self._sessions: dict[bytes, MemorySession] = {}
        self._lock = Lock()
        self._clock = clock
        self._limits = LoginLimits(clock)

    def account(self, username):
        return self.accounts.get(username)

    def reserve(self, username, peer):
        return self._limits.reserve(username, peer)

    def release(self, attempt):
        self._limits.release(attempt)

    def issue(self, account, key, previous_key, csrf):
        with self._lock:
            now = self._clock()
            session = MemorySession(
                account.user_id,
                account.display_name,
                csrf,
                now + SESSION_SECONDS,
                now + IDLE_SECONDS,
            )
            self._sessions = {
                k: v
                for k, v in self._sessions.items()
                if not v.expired(now) and k != previous_key
            }
            owned = [
                k for k, v in self._sessions.items() if v.user_id == account.user_id
            ]
            if len(owned) >= MAX_SESSIONS:
                del self._sessions[owned[0]]
            self._sessions[key] = session
            return session

    def get(self, key, refresh):
        with self._lock:
            session = self._sessions.get(key)
            now = self._clock()
            if session and session.expired(now):
                del self._sessions[key]
                return None
            if session and refresh:
                session = replace(session, idle_until=now + IDLE_SECONDS)
                self._sessions[key] = session
            return session

    def revoke(self, key):
        with self._lock:
            self._sessions.pop(key, None)


class AuthService:
    def __init__(self, store: MemoryStore | PostgresStore, origin: str):
        self.store = store
        self.origin = origin
        self._dummy = _hasher.hash(token_urlsafe())

    @classmethod
    def from_env(cls):
        origin = os.getenv("AUTH_ORIGIN", "http://localhost:3000")
        url = urlsplit(origin)
        if (
            not url.hostname
            or url.username is not None
            or origin != f"{url.scheme}://{url.netloc}"
            or not origin.isascii()
            or not (
                url.scheme == "https"
                or (
                    url.scheme == "http"
                    and url.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
        ):
            raise ValueError("AUTH_ORIGIN must be an HTTPS origin or local HTTP origin")
        backend = os.getenv("AUTH_BACKEND", "postgres")
        if backend == "postgres":
            return cls(PostgresStore(), origin)
        if backend != "memory":
            raise ValueError("Invalid AUTH_BACKEND")
        raw = os.getenv("AUTH_USERS_JSON", "[]")
        try:
            accounts = TypeAdapter(list[Account]).validate_json(raw)
            for account in accounts:
                encoded = account.password_hash.get_secret_value()
                if not encoded.startswith("$argon2id$"):
                    raise ValueError
                _hasher.check_needs_rehash(encoded)
        except ValueError:
            raise ValueError("Invalid AUTH_USERS_JSON or Argon2id hash") from None
        return cls(MemoryStore(accounts), origin)

    def login(
        self, username: str, password: str, previous: str | None, *, peer: str
    ) -> tuple[str, Session] | None:
        attempt = self.store.reserve(username, peer)
        account = self.store.account(username)
        encoded = account.password_hash.get_secret_value() if account else self._dummy
        if not _verifiers.acquire(blocking=False):
            self.store.release(attempt)
            raise LoginLimited(1)
        try:
            _hasher.verify(encoded, password)
        except VerificationError:
            return None
        finally:
            _verifiers.release()
        if account is None:
            return None
        self.store.release(attempt)
        token = token_urlsafe(32)
        session = self.store.issue(
            account,
            token_digest(token),
            token_digest(previous or ""),
            token_urlsafe(32),
        )
        return (token, session) if session else None

    def get(self, token: str, *, refresh: bool = False) -> Session | None:
        return self.store.get(token_digest(token), refresh)

    def revoke(self, token: str) -> None:
        self.store.revoke(token_digest(token))
