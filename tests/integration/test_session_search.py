"""B-02 → B-03 → B-04 using only public HTTP calls and a real PostgreSQL."""

from fastapi.testclient import TestClient

from app.main import create_app

ORIGIN = "https://test.example"


def browser():
    return TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_restart_replay_and_account_revocation(database):
    with browser() as client:
        identity = client.post(
            "/api/auth/login", json={"username": "alice", "password": "test-only"}
        ).json()
        client.headers["X-CSRF-Token"] = identity["csrf_token"]
        created = client.post(
            "/api/conversations", json={}, headers={"Idempotency-Key": "create"}
        )
        assert created.status_code == 201
        path = "/api/conversations/" + created.json()["conversation_id"]
        message = client.post(
            path + "/messages",
            json={"content": "컴퓨터공학 박사학위 소지자", "as_of": "2026-12-31"},
            headers={"Idempotency-Key": "question"},
        )
        assert message.status_code == 201
        draft = message.json()["draft"]
        token = client.cookies["session"]

    with browser() as client:
        client.cookies.set("session", token, domain="test.example", path="/api")
        client.headers["X-CSRF-Token"] = identity["csrf_token"]
        assert client.get(path + "/criteria").json()["draft"] == draft
        selected = {key: draft[key] for key in ("draft_id", "revision")}
        confirm = client.post(
            path + "/criteria/confirm",
            json=selected,
            headers={"Idempotency-Key": "confirm"},
        )
        assert confirm.status_code == 200
        query = {
            "criteria_version": confirm.json()["criteria_version"],
            "scope": {"type": "initial"},
            "limit": 2,
        }
        response = client.post(
            path + "/search", json=query, headers={"Idempotency-Key": "search"}
        )
        assert response.status_code == 201
        result = response.json()
        assert result["total"] == 3 and result["next_cursor"]

    with browser() as client:
        client.cookies.set("session", token, domain="test.example", path="/api")
        client.headers["X-CSRF-Token"] = identity["csrf_token"]
        replay = client.post(
            path + "/search", json=query, headers={"Idempotency-Key": "search"}
        )
        assert replay.json() == result
        url = path + "/results/" + result["result_id"]
        page = client.get(url, params={"cursor": result["next_cursor"]})
        assert page.status_code == 200
        assert [r["application_id"] for r in page.json()["items"]] == ["A09"]
        database.execute(
            "UPDATE app.users SET is_active=false WHERE id=%s", (identity["user_id"],)
        )
        for endpoint in (path, path + "/messages", path + "/criteria", url):
            assert client.get(endpoint).status_code == 401
        assert (
            client.post(
                path + "/search", json=query, headers={"Idempotency-Key": "search"}
            ).status_code
            == 401
        )
