import json

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from app.api.dependencies.auth import CurrentSession, require_owner
from app.auth.models import SESSION_SECONDS
from app.auth.service import AuthService
from app.main import create_app

ORIGIN = "https://demo.example"
LOGIN = {"username": "alice", "password": "fixture-only"}


@pytest.fixture(scope="module")
def accounts():
    hasher = PasswordHasher()
    return json.dumps(
        [
            dict(
                username=name,
                user_id=uid,
                display_name=name.title(),
                password_hash=hasher.hash(LOGIN["password"]),
            )
            for name, uid in [("alice", "u1"), ("bob", "u2")]
        ]
    )


@pytest.fixture
def client(monkeypatch, accounts):
    monkeypatch.setenv("AUTH_BACKEND", "memory")
    monkeypatch.setenv("AUTH_USERS_JSON", accounts)
    monkeypatch.setenv("AUTH_ORIGIN", ORIGIN)
    app = create_app()

    # Test-only resources model two owners and two separate conversations of u1.
    owners = {"c1": "u1", "c2": "u2", "c3": "u1"}
    parents = {"d1": "c1", "r1": "c1", "d2": "c2", "r2": "c2", "d3": "c3", "r3": "c3"}

    @app.get("/api/test-conversations/{cid}")
    @app.get("/api/test-conversations/{cid}/documents/{rid}")
    @app.get("/api/test-conversations/{cid}/results/{rid}")
    def resource(cid: str, session: CurrentSession, rid: str | None = None):
        parent = parents.get(rid, "") if rid else cid
        require_owner(
            session,
            owner_id=owners.get(parent),
            conversation_id=parent,
            requested_cid=cid,
        )
        return {"ok": True}

    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as browser:
        yield browser


def login(client, username="alice"):
    response = client.post("/api/auth/login", json={**LOGIN, "username": username})
    assert response.status_code == 200
    return response


def test_session_lifecycle(client):
    assert client.get("/api/auth/me").status_code == 401
    response = login(client)
    cookie = response.headers["set-cookie"]
    for flag in [
        "HttpOnly",
        "Secure",
        "SameSite=lax",
        "Path=/api",
        f"Max-Age={SESSION_SECONDS}",
    ]:
        assert flag in cookie
    identity = response.json()
    assert identity == {
        "user_id": "u1",
        "display_name": "Alice",
        "csrf_token": identity["csrf_token"],
    }
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/api/auth/me").json() == identity
    token = client.cookies["session"]
    assert token not in response.text
    csrf = {"X-CSRF-Token": identity["csrf_token"]}
    for headers in [
        {},
        {"X-CSRF-Token": "bad"},
        {**csrf, "Origin": "https://elsewhere.example"},
    ]:
        assert client.post("/api/auth/logout", headers=headers).status_code == 403
    out = client.post("/api/auth/logout", headers=csrf)
    assert out.status_code == 204 and not out.content
    assert "session" not in client.cookies
    client.cookies.set("session", token)
    assert client.get("/api/auth/me").status_code == 401


def test_bad_login(client):
    for body in [{**LOGIN, "password": "incorrect"}, {**LOGIN, "username": "unknown"}]:
        response = client.post("/api/auth/login", json=body)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHENTICATED"
        assert body["password"] not in response.text
    assert (
        client.post("/api/auth/login", json={**LOGIN, "user_id": "u2"}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/login", json=LOGIN, headers={"Origin": "https://other.example"}
        ).status_code
        == 403
    )
    del client.headers["Origin"]
    assert client.post("/api/auth/login", json=LOGIN).status_code == 403
    assert "session" not in client.cookies


def test_rotation_and_expiry(client, monkeypatch):
    service = client.app.state.auth
    monkeypatch.setattr(service.store, "_clock", lambda: 100)
    first = login(client)
    old = client.cookies["session"]
    second = login(client, "bob")
    assert second.json()["csrf_token"] != first.json()["csrf_token"]
    assert client.cookies["session"] != old and service.get(old) is None
    assert client.get("/api/auth/me").json()["user_id"] == "u2"
    monkeypatch.setattr(service.store, "_clock", lambda: 100 + SESSION_SECONDS)
    assert client.get("/api/auth/me").status_code == 401


def test_isolation(client):
    root = "/api/test-conversations/"
    assert client.get(root + "c1").status_code == 401
    login(client)
    for path in ["c1", "c1/documents/d1", "c1/results/r1"]:
        assert client.get(root + path).status_code == 200
    for path in [
        "missing",
        "c2",
        "c2/documents/d2",
        "c2/results/r2",
        "c1/documents/d2",
        "c1/results/r2",
        "c1/documents/d3",
        "c1/results/r3",
        "c1/results/unknown",
    ]:
        response = client.get(root + path + "?user_id=u2")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"
    login(client, "bob")
    assert client.get(root + "c1").status_code == 404
    assert client.get(root + "c2").status_code == 200


def test_default_and_invalid_configuration(monkeypatch):
    monkeypatch.setenv("AUTH_BACKEND", "memory")
    monkeypatch.delenv("AUTH_USERS_JSON", raising=False)
    monkeypatch.delenv("AUTH_ORIGIN", raising=False)
    assert AuthService.from_env().login("demo", "demo", None, peer="local") is None
    monkeypatch.setenv("AUTH_ORIGIN", "http://external.example")
    with pytest.raises(ValueError, match="AUTH_ORIGIN"):
        AuthService.from_env()
    monkeypatch.setenv("AUTH_ORIGIN", ORIGIN)
    monkeypatch.setenv("AUTH_USERS_JSON", "private")
    with pytest.raises(ValueError, match="AUTH_USERS_JSON") as error:
        AuthService.from_env()
    assert "private" not in str(error.value)


def test_login_limit_and_recovery(client, monkeypatch):
    from app.auth.limits import PER_USERNAME, WINDOW_SECONDS

    now = [0]
    monkeypatch.setattr(client.app.state.auth.store._limits, "_clock", lambda: now[0])
    for _ in range(PER_USERNAME):
        response = client.post("/api/auth/login", json={**LOGIN, "password": "wrong"})
        assert response.status_code == 401
    blocked = client.post("/api/auth/login", json=LOGIN)
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == str(WINDOW_SECONDS)
    assert blocked.headers["cache-control"] == "no-store"
    assert blocked.json()["error"]["code"] == "LOGIN_LIMITED"
    assert "session" not in client.cookies
    login(client, "bob")
    now[0] += WINDOW_SECONDS
    login(client)


def test_idle_expiry_and_absolute_deadline(client, monkeypatch):
    from app.auth.models import IDLE_SECONDS

    now = [0]
    monkeypatch.setattr(client.app.state.auth.store, "_clock", lambda: now[0])
    login(client)
    now[0] += IDLE_SECONDS - 1
    assert client.get("/api/auth/me").status_code == 200
    now[0] += IDLE_SECONDS - 1
    assert client.post("/api/auth/logout").status_code == 403
    now[0] += 1
    assert client.get("/api/auth/me").status_code == 401
    login(client)
    deadline = now[0] + SESSION_SECONDS
    while now[0] + IDLE_SECONDS // 2 < deadline:
        now[0] += IDLE_SECONDS // 2
        assert client.get("/api/auth/me").status_code == 200
    now[0] = deadline
    assert client.get("/api/auth/me").status_code == 401


def test_max_sessions_per_user(client):
    from app.auth.models import MAX_SESSIONS

    service = client.app.state.auth
    login(client, "bob")
    other = client.cookies["session"]
    tokens = []
    for _ in range(MAX_SESSIONS + 1):
        client.cookies.clear()
        login(client)
        tokens.append(client.cookies["session"])
    assert service.get(tokens[0]) is None
    assert service.get(other) is not None
    assert all(service.get(token) for token in tokens[1:])


def test_duplicate_csrf_rejected(client):
    csrf = login(client).json()["csrf_token"]
    response = client.post("/api/auth/logout", headers=[("X-CSRF-Token", csrf)] * 2)
    assert response.status_code == 403
    assert client.get("/api/auth/me").status_code == 200
