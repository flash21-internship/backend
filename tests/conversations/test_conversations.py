from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.auth.postgres import create_user
from app.conversations import repository as conversations
from app.main import create_app

ROOT = "/api/conversations"
ORIGIN = "https://test.example"


def browser():
    return TestClient(create_app(), base_url=ORIGIN, headers={"Origin": ORIGIN})


def login(client, name="alice"):
    result = client.post(
        "/api/auth/login", json={"username": name, "password": "test-only"}
    )
    assert result.status_code == 200
    client.headers["X-CSRF-Token"] = result.json()["csrf_token"]
    return result.json()["user_id"]


@pytest.fixture
def client(database):
    with browser() as http:
        login(http)
        yield http


def post(client, path, key, body):
    return client.post(path, headers={"Idempotency-Key": key}, json=body)


def create(client, key="first"):
    response = post(client, ROOT, key, {})
    assert response.status_code == 201
    return response.json()["conversation_id"]


def test_create_and_replay_after_restart(client):
    cid = create(client)
    original = client.get(f"{ROOT}/{cid}")
    assert original.headers["cache-control"] == "no-store"
    assert original.json()["title"] == "새 대화"
    with browser() as other:
        login(other)
        assert post(other, ROOT, "first", {}).json() == original.json()
        assert post(other, ROOT, "first", {"title": "변경"}).status_code == 409
        assert other.get(ROOT).json() == {
            "items": [original.json()],
            "next_cursor": None,
        }


def test_message_replay_and_conflict(client, database):
    path = f"{ROOT}/{create(client)}/messages"
    body = {"content": "  교수 검색\n두 번째 줄  "}
    original = post(client, path, "m1", body)
    assert original.status_code == 201
    expected = database.execute(
        "SELECT (clock_timestamp() AT TIME ZONE 'Asia/Seoul')::date"
    ).fetchone()[0]
    assert date.fromisoformat(original.json()["as_of"]) == expected
    with browser() as new:
        login(new)
        assert post(new, path, "m1", body).json() == original.json()
        for diff in [{"content": "다른 질문"}, {**body, "as_of": "2025-01-01"}]:
            conflict = post(new, path, "m1", diff)
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
        page = new.get(path).json()
        assert len(page["items"]) == 1
        item = page["items"][0]
        assert item["role"] == "user" and item["content"] == body["content"]
        assert item["message_id"] == original.json()["user_message_id"]


def test_owner_isolation_and_scoped_keys(client):
    cid = create(client)
    path = f"{ROOT}/{cid}"
    message = post(client, path + "/messages", "same", {"content": "비공개"})
    create_user("bob", "Bob", "test-only")
    login(client, "bob")
    assert client.get(ROOT).json()["items"] == []
    for target in [path, path + "/messages", f"{ROOT}/{uuid4()}"]:
        assert client.get(target).status_code == 404
    assert (
        post(client, path + "/messages", "same", {"content": "비공개"}).status_code
        == 404
    )
    assert client.get(ROOT, params={"cursor": cid}).status_code == 422
    own = create(client)
    assert own != cid
    own_path = f"{ROOT}/{own}/messages"
    assert post(client, own_path, "same", {"content": "다른 질문"}).status_code == 201
    assert (
        client.get(
            own_path, params={"cursor": message.json()["user_message_id"]}
        ).status_code
        == 422
    )


def test_cursor_order_and_limits(client):
    ids = [create(client, str(i)) for i in range(3)]
    page = client.get(ROOT, params={"limit": 2}).json()
    assert [c["conversation_id"] for c in page["items"]] == ids[:0:-1]
    last = client.get(ROOT, params={"cursor": page["next_cursor"]}).json()
    assert last["next_cursor"] is None and last["items"][0]["conversation_id"] == ids[0]
    path = f"{ROOT}/{ids[0]}/messages"
    for i in range(3):
        saved = post(client, path, str(i), {"content": str(i), "as_of": "2026-01-01"})
        assert saved.json()["as_of"] == "2026-01-01"
    page = client.get(path, params={"limit": 2}).json()
    assert [m["content"] for m in page["items"]] == ["0", "1"]
    last = client.get(path, params={"cursor": page["next_cursor"]}).json()
    assert last["next_cursor"] is None and last["items"][0]["content"] == "2"
    for limit in [0, 101]:
        assert client.get(path, params={"limit": limit}).status_code == 422


def test_validation_and_csrf(client):
    assert client.post(ROOT, json={}).status_code == 422
    assert post(client, ROOT, "key", {"user_id": str(uuid4())}).status_code == 422
    assert post(client, ROOT, "key", {"title": "  "}).status_code == 422
    path = f"{ROOT}/{create(client)}/messages"
    for body in [
        {"content": "  "},
        {"content": "a\x00b"},
        {"content": "x" * 16001},
        {"content": "x", "role": "assistant"},
        {"content": "x", "as_of": 0},
    ]:
        assert post(client, path, "key", body).status_code == 422
    del client.headers["X-CSRF-Token"]
    assert post(client, path, "key", {"content": "x"}).status_code == 403
    assert client.get(path).json()["items"] == []
    client.cookies.clear()
    assert client.get(ROOT).status_code == 401


def test_simultaneous_retries(client, database):
    uid = client.get("/api/auth/me").json()["user_id"]
    cid = UUID(create(client))

    def save(_):
        try:
            return conversations.append_message(uid, cid, "질문", None, "duplicate")[
                "user_message_id"
            ]
        except conversations.InProgress:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = set(pool.map(save, range(12)))
    ids.discard(None)
    assert len(ids) == 1
    assert database.execute("SELECT count(*) FROM app.messages").fetchone() == (1,)
    with conversations.transaction() as pending:
        conversations.reserve(pending, f"messages:{uid}:{cid}", "busy")
        response = post(client, f"{ROOT}/{cid}/messages", "busy", {"content": "x"})
        assert response.status_code == 409 and response.json()["error"]["retryable"]


def test_openapi():
    spec = create_app().openapi()
    for path in [ROOT, ROOT + "/{cid}/messages"]:
        op = spec["paths"][path]["post"]
        assert op["security"]
        assert {"X-CSRF-Token", "Idempotency-Key"} <= {
            p["name"] for p in op["parameters"]
        }
