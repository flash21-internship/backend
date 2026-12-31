"""Exercise the M2 HTTP contract against an isolated application database."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.api.dependencies.conversations import services
from app.auth.postgres import create_user
from app.db import migrations
from app.first_search.contracts import Matches
from app.first_search.mocks import MockAI, MockSearch
from app.first_search.service import FirstSearch
from app.main import create_app

INITIAL = {"type": "initial"}
BASE = {"type": "base", "candidate_version": 1}
QUESTION = {"content": "인공지능 분야 교수를 찾아줘.", "as_of": "2026-12-31"}


def target(result):
    return {**BASE, "type": "result", "result_id": result["result_id"]}


def login(client, name):
    response = client.post(
        "/api/auth/login", json={"username": name, "password": "test-only"}
    )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response.json()["user_id"]


def post(client, url, body, key=None, status=200):
    response = client.post(
        url, json=body, headers={"Idempotency-Key": key or str(uuid4())}
    )
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def draft(c, path):
    data = post(c, path + "/messages", QUESTION, status=201)["draft"]
    return {"draft_id": data["draft_id"], "revision": data["revision"]}


def confirm(c, path, scope):
    data = post(c, path + "/criteria/confirm", {**draft(c, path), "scope": scope})
    assert data["scope"] == scope
    return {"criteria_version": data["criteria_version"], "scope": scope}


def run(c, path, scope, limit=20):
    return post(
        c, path + "/search", {**confirm(c, path, scope), "limit": limit}, status=201
    )


def rows(ids):
    return Matches(
        items=[
            dict(
                application_id=i,
                evidence=[
                    dict(id="e" + i, title="분야", type="profile", criterion_id="k1")
                ],
                matched_preferred=[],
            )
            for i in ids
        ],
        unverifiable=[],
    )


@pytest.fixture
def chat(database):
    origin = "https://test.example"
    with TestClient(create_app(), base_url=origin, headers={"Origin": origin}) as c:
        login(c, "alice")
        cid = post(c, "/api/conversations", {}, status=201)["conversation_id"]
        engine = MockSearch()
        c.app.dependency_overrides[services] = lambda: FirstSearch(MockAI(), engine)
        yield c, "/api/conversations/" + cid, engine


def test_scope_and_selection(chat, monkeypatch):
    c, path, engine = chat
    pages = iter(["123", "12", "234", "234", "4"])
    monkeypatch.setattr(engine, "search", lambda _: rows(next(pages)))
    url = path + "/results"
    assert c.get(url).json() == dict(
        active_result_id=None,
        root_result_id=None,
        candidate_version=None,
        selection_revision=0,
        items=[],
        pending_search=None,
        next_cursor=None,
    )
    root = run(c, path, INITIAL, limit=1)
    narrow = run(c, path, BASE, limit=1)
    child = run(c, path, target(narrow))
    assert [r["application_id"] for r in child["items"]] == ["2"]
    assert child["base_result_id"] == narrow["result_id"]
    assert c.get(url + "/" + child["result_id"]).json() == child
    assert c.get(url + "/" + root["result_id"]).json()["total"] == 3
    history = c.get(url, params={"limit": 2}).json()
    assert history["active_result_id"] == child["result_id"]
    assert [x["label"] for x in history["items"]] == ["R3", "R2"]
    second = c.get(url, params={"cursor": history["next_cursor"]}).json()
    assert [x["label"] for x in second["items"]] == ["R1"]
    assert c.get(url, params={"cursor": root["next_cursor"]}).status_code == 422
    selection = path + "/result-selection"
    body = dict(target=target(narrow), selection_revision=3)
    selected = post(c, selection, body, "select")
    assert selected["active_result_id"] == narrow["result_id"]
    post(c, selection, body, status=409)
    back = post(c, selection, dict(target=BASE, selection_revision=4))
    assert back["active_result_id"] == root["result_id"] == back["root_result_id"]
    assert post(c, selection, body, "select") == selected
    assert c.get(url).json()["active_result_id"] == root["result_id"]
    broad = run(c, path, BASE)
    assert broad["base_result_id"] == root["result_id"]
    assert [r["application_id"] for r in broad["items"]] == ["2", "3"]
    empty = run(c, path, BASE)
    assert empty["total"] == 0
    assert (
        run(c, path, target(empty))["total"] == 0
    )  # iterator exhausted; no engine call
    migrations.migrate()
    assert [x["label"] for x in c.get(url).json()["items"]] == [
        f"R{i}" for i in range(6, 0, -1)
    ]


def test_replacement_failure_and_retry(chat, monkeypatch):
    c, path, engine = chat
    first = run(c, path, INITIAL)
    post(c, path + "/criteria/cancel", draft(c, path), status=204)
    assert c.get(path + "/results").json()["pending_search"] is None
    body = confirm(c, path, INITIAL)
    with monkeypatch.context() as patch:

        def timeout(_):
            raise TimeoutError

        patch.setattr(engine, "search", timeout)
        post(c, path + "/search", body, "retry", 504)
    state = c.get(path + "/results").json()
    assert state["pending_search"] == dict(body, limit=20)
    assert (
        state["candidate_version"] == 1
        and state["active_result_id"] == first["result_id"]
    )
    second = post(c, path + "/search", body, "retry", 201)
    assert second["candidate_version"] == 2 and second["label"] == "R2"
    assert post(c, path + "/search", body, "retry", 201) == second
    assert c.get(path + "/results/" + first["result_id"]).json() == first
    post(
        c,
        path + "/result-selection",
        dict(selection_revision=2, target=target(first)),
        status=409,
    )
    post(c, path + "/criteria/confirm", {**draft(c, path), "scope": BASE}, status=409)


def test_scope_is_fixed_and_checked(chat, monkeypatch):
    c, path, engine = chat
    root = run(c, path, INITIAL)
    selection = draft(c, path)
    for scope in (
        dict(BASE, application_ids=["4"]),
        dict(type="result", candidate_version=1),
        dict(BASE, candidate_version=True),
    ):
        post(c, path + "/criteria/confirm", {**selection, "scope": scope}, status=422)
    post(
        c,
        path + "/criteria/confirm",
        {**selection, "scope": dict(target(root), result_id=str(uuid4()))},
        status=404,
    )
    confirmed = post(c, path + "/criteria/confirm", {**selection, "scope": BASE})
    body = dict(criteria_version=confirmed["criteria_version"], scope=BASE)
    post(c, path + "/search", dict(body, scope=INITIAL), status=409)
    for bad in (
        rows(["outside"]),
        Matches(
            items=[],
            unverifiable=[
                dict(criterion_id="k1", application_id="outside", reason="missing")
            ],
        ),
    ):
        monkeypatch.setattr(engine, "search_within", lambda *_: bad)
        post(c, path + "/search", body, "same", 502)
    assert len(c.get(path + "/results").json()["items"]) == 1
    monkeypatch.setattr(engine, "search_within", None)
    assert (
        post(c, path + "/search", body, "same", 503)["error"]["code"]
        == "SEARCH_UNAVAILABLE"
    )
    create_user("bob", "Bob", "test-only")
    login(c, "bob")
    assert c.get(path + "/results").status_code == 404
    post(
        c,
        path + "/result-selection",
        dict(selection_revision=1, target=BASE),
        status=404,
    )


def test_selection_during_search_prevents_late_activation(chat, monkeypatch):
    c, path, engine = chat
    root = run(c, path, INITIAL)
    run(c, path, BASE)
    body = confirm(c, path, BASE)

    def switch(*_):
        post(c, path + "/result-selection", dict(selection_revision=2, target=BASE))
        return rows(["A01"])

    monkeypatch.setattr(engine, "search_within", switch)
    post(c, path + "/search", body, status=409)
    history = c.get(path + "/results").json()
    assert history["active_result_id"] == root["result_id"]
    assert len(history["items"]) == 2


def test_m1_upgrade_and_request_replay(monkeypatch, request):
    # Build a fresh disposable DB with only the first four migrations.
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", migrations.MIGRATIONS[:4])
        conn = request.getfixturevalue("database")
    origin = "https://test.example"
    with TestClient(create_app(), base_url=origin, headers={"Origin": origin}) as c:
        login(c, "alice")
        cid = post(c, "/api/conversations", {}, status=201)["conversation_id"]
        path = "/api/conversations/" + cid
        criterion = MockAI().extract(QUESTION["content"], QUESTION["as_of"])
        criterion.update(preferred=[], unverifiable=[], criteria_version=1)
        conn.execute(
            "INSERT INTO app.criteria_versions VALUES (%s,1,%s)",
            (cid, Jsonb(criterion)),
        )
        matches = rows(["A01"]).model_dump(mode="json")
        rid = conn.execute(
            "INSERT INTO app.initial_results(conversation_id,criteria_version,candidate_version,matches) VALUES (%s,1,1,%s) RETURNING id",
            (cid, Jsonb(matches)),
        ).fetchone()[0]
        conn.execute(
            "UPDATE app.conversations SET criteria_version=1,candidate_version=1,active_result_id=%s WHERE id=%s",
            (rid, cid),
        )
        payload = dict(criteria_version=1, scope=INITIAL, limit=20)
        old = dict(
            **matches,
            result_id=str(rid),
            label="R1",
            source="mock",
            criteria_version=1,
            candidate_version=1,
            base_result_id=None,
            total=1,
            next_cursor=None,
        )
        conn.execute(
            "INSERT INTO app.criteria_requests VALUES (%s,'search','old',%s,%s)",
            (cid, Jsonb(payload), Jsonb(old)),
        )
        migrations.migrate()
        migrations.migrate()
        restored = c.get(path + "/results/" + str(rid)).json()
        assert restored["result_id"] == str(rid) and restored["scope"] == INITIAL
        assert post(c, path + "/search", payload, "old", 201) == restored
        assert run(c, path, BASE)["label"] == "R2"


def test_cross_conversation_and_key_conflict(chat):
    c, path, _ = chat
    root = run(c, path, INITIAL)
    run(c, path, BASE)
    cursor = c.get(path + "/results?limit=1").json()["next_cursor"]
    other = (
        "/api/conversations/"
        + post(c, "/api/conversations", {}, status=201)["conversation_id"]
    )
    run(c, other, INITIAL)
    assert c.get(other + "/results", params={"cursor": cursor}).status_code == 422
    assert c.get(other + "/results/" + root["result_id"]).status_code == 404
    post(
        c,
        other + "/criteria/confirm",
        {**draft(c, other), "scope": target(root)},
        status=404,
    )
    body = dict(selection_revision=2, target=BASE)
    post(c, path + "/result-selection", body, "key")
    error = post(
        c, path + "/result-selection", dict(body, target=target(root)), "key", 409
    )
    assert error["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_documented_operation_examples():
    import json
    from pathlib import Path
    from app.api.routers.search import Confirmation, Result
    from app.first_search.schemas import Confirm, History, Search, SelectResult, State

    spec = json.loads(
        (Path(__file__).parents[2] / "docs" / "M2.openapi.json").read_text()
    )
    live = create_app().openapi()["paths"]
    for endpoint, request_model, response_model in [
        ("criteria/confirm", Confirm, Confirmation),
        ("search", Search, Result),
        ("results", None, History),
        ("results/{rid}", None, Result),
        ("result-selection", SelectResult, State),
    ]:
        url = "/api/conversations/{cid}/" + endpoint
        method = "post" if request_model else "get"
        operation = spec["paths"][url][method]
        if request_model:
            request_model.model_validate(
                operation["requestBody"]["content"]["application/json"]["example"]
            )
        status = "201" if request_model is Search else "200"
        assert status in live[url][method]["responses"]
        response_model.model_validate(
            operation["responses"][status]["content"]["application/json"]["example"]
        )
