"""PostgreSQL persistence for authentication. DDL is run explicitly by an operator."""

from contextlib import contextmanager
from math import ceil
from pathlib import Path

import psycopg

from app.auth.limits import PER_PEER, PER_USERNAME, TOTAL, WINDOW_SECONDS, LoginLimited
from app.auth.models import (
    IDLE_SECONDS,
    MAX_SESSIONS,
    SESSION_SECONDS,
    Account,
    Session,
    token_digest,
)


class AuthUnavailable(Exception):
    pass


@contextmanager
def connection():
    try:
        with psycopg.connect(
            connect_timeout=3, options="-c statement_timeout=5000"
        ) as conn:
            yield conn
    except psycopg.Error:
        raise AuthUnavailable from None


def migrate():
    directory = Path(__file__).parents[1] / "migrations"
    with connection() as conn:
        for name in ("001_auth.sql", "002_conversations.sql", "003_first_search.sql"):
            conn.execute((directory / name).read_text(encoding="utf-8"))


def create_user(username: str, display_name: str, password: str):
    from argon2 import PasswordHasher

    if (
        not username.strip()
        or not display_name.strip()
        or not 1 <= len(password) <= 1024
    ):
        raise ValueError("Invalid user details")
    encoded = PasswordHasher().hash(password)
    with connection() as conn:
        conn.execute(
            "INSERT INTO app.users(username,display_name,password_hash) VALUES (%s,%s,%s)",
            (username, display_name, encoded),
        )


class PostgresStore:
    def reserve(self, username, peer):
        # Serialize only the short count/insert transaction, never password verification.
        with connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(2102, 1)")
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            conn.execute(
                "DELETE FROM app.login_attempts WHERE expires_at <= %s", (now,)
            )
            user_key, peer_key = token_digest(username), token_digest(peer)
            count, first, users, user_first, peers, peer_first = conn.execute(
                """
                SELECT count(*), min(expires_at),
                    count(*) FILTER (WHERE username_hash=%(u)s),
                    min(expires_at) FILTER (WHERE username_hash=%(u)s),
                    count(*) FILTER (WHERE peer_hash=%(p)s),
                    min(expires_at) FILTER (WHERE peer_hash=%(p)s)
                FROM app.login_attempts
            """,
                {"u": user_key, "p": peer_key},
            ).fetchone()
            limits = [
                (count, TOTAL, first),
                (users, PER_USERNAME, user_first),
                (peers, PER_PEER, peer_first),
            ]
            until = max(
                (expiry for n, limit, expiry in limits if n >= limit), default=now
            )
            if until > now:
                raise LoginLimited(ceil((until - now).total_seconds()))
            return conn.execute(
                """
                INSERT INTO app.login_attempts(username_hash, peer_hash, expires_at)
                VALUES (%s,%s,%s + make_interval(secs => %s)) RETURNING id
            """,
                (user_key, peer_key, now, WINDOW_SECONDS),
            ).fetchone()[0]

    def release(self, attempt):
        with connection() as conn:
            conn.execute("DELETE FROM app.login_attempts WHERE id=%s", (attempt,))

    def account(self, username):
        with connection() as conn:
            row = conn.execute(
                "SELECT id,display_name,password_hash FROM app.users WHERE username=%s AND is_active",
                (username,),
            ).fetchone()
        if row:
            return Account(
                user_id=str(row[0]),
                username=username,
                display_name=row[1],
                password_hash=row[2],
            )
        return None

    def issue(self, account, key, previous_key, csrf):
        with connection() as conn:
            # Serialize per-account rotation and recheck credentials after Argon2.
            row = conn.execute(
                """
                SELECT display_name FROM app.users
                WHERE id=%s AND username=%s AND password_hash=%s AND is_active FOR UPDATE
            """,
                (
                    account.user_id,
                    account.username,
                    account.password_hash.get_secret_value(),
                ),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "DELETE FROM app.sessions WHERE LEAST(expires_at,idle_until)<=statement_timestamp()"
            )
            conn.execute(
                "DELETE FROM app.sessions WHERE token_hash=%s", (previous_key,)
            )
            conn.execute(
                """
                DELETE FROM app.sessions WHERE token_hash IN (
                    SELECT token_hash FROM app.sessions WHERE user_id=%s
                    ORDER BY created_at DESC, token_hash OFFSET %s
                )
            """,
                (account.user_id, MAX_SESSIONS - 1),
            )
            conn.execute(
                """
                INSERT INTO app.sessions(token_hash,user_id,csrf_token,expires_at,idle_until)
                VALUES (%s,%s,%s,statement_timestamp()+make_interval(secs => %s),
                        statement_timestamp()+make_interval(secs => %s))
            """,
                (key, account.user_id, csrf, SESSION_SECONDS, IDLE_SECONDS),
            )
            return Session(account.user_id, row[0], csrf)

    def get(self, key, refresh):
        if refresh:
            sql = """
                UPDATE app.sessions AS s SET idle_until=clock_timestamp()+make_interval(secs => %s)
                FROM app.users AS u WHERE s.user_id=u.id AND u.is_active AND s.token_hash=%s
                AND LEAST(s.expires_at,s.idle_until)>clock_timestamp()
                RETURNING u.id,u.display_name,s.csrf_token
            """
            args = (IDLE_SECONDS, key)
        else:
            sql = """
                SELECT u.id,u.display_name,s.csrf_token FROM app.sessions s
                JOIN app.users u ON u.id=s.user_id WHERE u.is_active AND s.token_hash=%s
                AND LEAST(s.expires_at,s.idle_until)>clock_timestamp()
            """
            args = (key,)
        with connection() as conn:
            row = conn.execute(sql, args).fetchone()
        return Session(str(row[0]), row[1], row[2]) if row else None

    def revoke(self, key):
        with connection() as conn:
            conn.execute("DELETE FROM app.sessions WHERE token_hash=%s", (key,))
