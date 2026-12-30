"""Single-process authentication for development until shared storage is agreed."""

import os
from dataclasses import dataclass, replace
from hashlib import sha256
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from pydantic import BaseModel, Field, SecretStr, TypeAdapter

from app.login_limits import LoginLimited, LoginLimits

IDLE_SECONDS = 30 * 60
MAX_SESSIONS = 5
SESSION_SECONDS = 8 * 60 * 60
_hasher = PasswordHasher()
# Bound the memory used by concurrent Argon2 verifications.
_verifiers = BoundedSemaphore(2)


class Account(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    password_hash: SecretStr


@dataclass(frozen=True)
class Session:
    user_id: str
    display_name: str
    csrf_token: str
    expires_at: float
    idle_until: float

    def expired(self, now: float) -> bool:
        return now >= min(self.expires_at, self.idle_until)


def _key(token: str) -> bytes:
    return sha256(token.encode()).digest()


class AuthService:
    def __init__(
        self,
        accounts: list[Account],
        origin: str,
        clock: Callable[[], float] = monotonic,
    ):
        self.origin = origin
        self.accounts = {a.username: a for a in accounts}
        if len(self.accounts) != len(accounts) or len(
            {a.user_id for a in accounts}
        ) != len(accounts):
            raise ValueError("Duplicate username or user_id")
        self._dummy = _hasher.hash(token_urlsafe()) if accounts else ""
        self._sessions: dict[bytes, Session] = {}
        self._lock = Lock()
        self._clock = clock
        self._limits = LoginLimits(clock)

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
        return cls(accounts, origin)

    def login(
        self, username: str, password: str, previous: str | None, *, peer: str
    ) -> tuple[str, Session] | None:
        if not self.accounts:
            return None
        account = self.accounts.get(username)
        encoded = account.password_hash.get_secret_value() if account else self._dummy
        attempt = self._limits.reserve(username, peer)
        if not _verifiers.acquire(blocking=False):
            self._limits.release(attempt)
            raise LoginLimited(1)
        try:
            _hasher.verify(encoded, password)
        except VerificationError:
            return None
        finally:
            _verifiers.release()
        if account is None:
            return None
        self._limits.release(attempt)
        token = token_urlsafe(32)
        previous_key = _key(previous or "")
        with self._lock:
            now = self._clock()
            session = Session(
                account.user_id,
                account.display_name,
                token_urlsafe(32),
                now + SESSION_SECONDS,
                now + IDLE_SECONDS,
            )
            self._sessions = {
                key: value
                for key, value in self._sessions.items()
                if not value.expired(now) and key != previous_key
            }
            owned = [
                key
                for key, value in self._sessions.items()
                if value.user_id == account.user_id
            ]
            if len(owned) >= MAX_SESSIONS:
                del self._sessions[owned[0]]
            self._sessions[_key(token)] = session
        return token, session

    def get(self, token: str, *, refresh: bool = False) -> Session | None:
        key = _key(token)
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

    def revoke(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(_key(token), None)
