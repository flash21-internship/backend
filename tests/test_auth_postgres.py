"""Opt in with AUTH_TEST_POSTGRES=1 and a disposable PostgreSQL cluster."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from app.auth import MAX_SESSIONS, AuthService
from app.auth_db import PostgresStore, create_user, migrate
from app.login_limits import PER_USERNAME, LoginLimited
from app.main import create_app

ORIGIN = "https://test.example"
LOGIN = {"username": "alice", "password": "test-only"}


@pytest.fixture
def database(monkeypatch):
    if os.getenv("AUTH_TEST_POSTGRES") != "1":
        pytest.skip("requires AUTH_TEST_POSTGRES=1")
    name = "test_auth_" + uuid4().hex
    identifier = sql.Identifier(name)
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            monkeypatch.setenv("PGDATABASE", name)
            monkeypatch.setenv("AUTH_ORIGIN", ORIGIN)
            monkeypatch.delenv("AUTH_BACKEND", raising=False)
            migrate()
            create_user("alice", "Alice", LOGIN["password"])
            migrate()
            with psycopg.connect(autocommit=True) as conn:
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))


def browser():
    return TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_restart_rotation_logout(database):
    with browser() as client:
        result = client.post("/api/auth/login", json=LOGIN)
        assert result.status_code == 200
        token = client.cookies["session"]
        identity = result.json()
        assert identity["display_name"] == "Alice"
        assert database.execute(
            "SELECT octet_length(token_hash) FROM app.sessions"
        ).fetchone() == (32,)
        assert database.execute(
            "SELECT count(*) FROM app.login_attempts"
        ).fetchone() == (0,)
    with browser() as client:
        client.cookies.set("session", token, domain="test.example", path="/api")
        assert client.get("/api/auth/me").json() == identity
        new = client.post("/api/auth/login", json=LOGIN)
        assert new.status_code == 200
        assert AuthService.from_env().get(token) is None
        assert (
            client.post(
                "/api/auth/logout", headers={"X-CSRF-Token": new.json()["csrf_token"]}
            ).status_code
            == 204
        )
        assert database.execute("SELECT count(*) FROM app.sessions").fetchone() == (0,)


def test_account_changes_and_deadlines(database):
    auth = AuthService.from_env()

    def login():
        return auth.login("alice", LOGIN["password"], None, peer="test")[0]

    for query in [
        "UPDATE app.sessions SET idle_until=now()",
        "UPDATE app.sessions SET expires_at=now()",
        "UPDATE app.users SET is_active=false",
    ]:
        token = login()
        database.execute(query)
        assert auth.get(token, refresh=True) is None
    assert auth.login("alice", LOGIN["password"], None, peer="test") is None
    database.execute("UPDATE app.users SET is_active=true")
    assert auth.get(token) is None
    token = login()
    create_user("bob", "Bob", "other-password")
    database.execute(
        "UPDATE app.users SET password_hash=(SELECT password_hash FROM app.users WHERE username='bob') WHERE username='alice'"
    )
    assert auth.get(token) is None


def test_shared_login_limit(database):
    with browser() as client:
        for _ in range(PER_USERNAME):
            assert (
                client.post(
                    "/api/auth/login", json={**LOGIN, "password": "incorrect"}
                ).status_code
                == 401
            )
    with browser() as client:
        response = client.post("/api/auth/login", json=LOGIN)
        assert response.status_code == 429 and int(response.headers["retry-after"]) > 0
        database.execute("UPDATE app.login_attempts SET expires_at=now()")
        assert client.post("/api/auth/login", json=LOGIN).status_code == 200


def test_concurrent_limits_and_session_cap(database):
    store = PostgresStore()
    account = store.account("alice")

    def issue(i):
        return store.issue(account, i.to_bytes(32), b"", "csrf")

    def reserve(i):
        try:
            return store.reserve("alice", str(i))
        except LoginLimited:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(issue, range(MAX_SESSIONS + 5)))
        assert (
            sum(item is not None for item in pool.map(reserve, range(12)))
            == PER_USERNAME
        )
    assert database.execute("SELECT count(*) FROM app.sessions").fetchone() == (
        MAX_SESSIONS,
    )


def test_database_failure_is_not_memory_fallback(monkeypatch):
    monkeypatch.setenv("AUTH_BACKEND", "postgres")
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "1")
    monkeypatch.setenv("AUTH_ORIGIN", ORIGIN)
    with browser() as client:
        result = client.post("/api/auth/login", json=LOGIN)
        assert result.status_code == 503
        assert result.json()["error"]["code"] == "AUTH_UNAVAILABLE"
        assert "session" not in client.cookies
