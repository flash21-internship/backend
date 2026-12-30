from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.dependencies.conversations import services
from app.auth.postgres import create_user
from app.conversations import repository as db
from app.first_search.contracts import (
    Criteria,
    Search,
    SearchRejected,
    SearchUnavailable,
)
from app.first_search.mocks import MockAI, MockSearch, UnsupportedExample
from app.first_search.service import FirstSearch
from app.main import create_app


def login(client, name):
    response = client.post(
        "/api/auth/login", json={"username": name, "password": "test-only"}
    )
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response.json()["user_id"]


def send(client, path, body, key=None, method="POST"):
    return client.request(
        method, path, json=body, headers={"Idempotency-Key": key or str(uuid4())}
    )


@pytest.fixture
def chat(database):
    origin = "https://test.example"
    with TestClient(
        create_app(), base_url=origin, headers={"Origin": origin}
    ) as client:
        uid = login(client, "alice")
        cid = send(client, "/api/conversations", {}).json()["conversation_id"]
        yield client, f"/api/conversations/{cid}", uid


QUESTION = {"content": "인공지능 분야 교수를 찾아줘.", "as_of": "2026-12-31"}
SEARCH = {"criteria_version": 1, "scope": {"type": "initial"}, "limit": 2}


def propose(c, path, question=QUESTION):
    draft = send(c, path + "/messages", question).json()["draft"]
    return {"draft_id": draft["draft_id"], "revision": draft["revision"]}


def test_workflow_and_replay(chat, database):
    c, path, _ = chat
    criteria = path + "/criteria"
    assert c.get(criteria).json() == {"draft": None, "confirmed": None}
    initial = {**QUESTION, "as_of": "2026-11-01"}
    first = send(c, path + "/messages", initial, "message")
    assert first.status_code == 201
    draft = first.json()["draft"]
    assert draft == c.get(criteria).json()["draft"]
    assert first.json()["assistant_message_id"]
    assert [m["role"] for m in c.get(path + "/messages").json()["items"]] == [
        "user",
        "assistant",
    ]
    sel = {"draft_id": draft["draft_id"], "revision": 1}
    edit = {
        **sel,
        "as_of": "2026-12-31",
        "preferred": [
            {
                "id": "p",
                "field": "top_first_author_count",
                "operator": "gte",
                "value": 1,
                "years": 2,
            }
        ],
    }
    modified = send(c, criteria, edit, "update", "PATCH")
    assert modified.json()["revision"] == 2
    assert send(c, criteria, edit, "update", "PATCH").json() == modified.json()
    assert (
        send(
            c, criteria, {**edit, "as_of": "2026-11-01"}, "update", "PATCH"
        ).status_code
        == 409
    )
    assert send(c, criteria + "/confirm", sel).status_code == 409
    sel["revision"] = 2
    confirm = send(c, criteria + "/confirm", sel, "confirm")
    assert confirm.json()["criteria_version"] == 1
    assert send(c, criteria + "/confirm", sel, "confirm").json() == confirm.json()
    assert c.get(criteria).json()["confirmed"]["as_of"] == "2026-12-31"
    assert send(c, path + "/messages", initial, "message").json() == first.json()
    assert c.get(criteria).json()["draft"] is None
    saved = send(c, path + "/search", SEARCH, "run")
    assert saved.status_code == 201
    result = saved.json()
    assert (
        result["total"] == 6 and result["source"] == "mock" and result["label"] == "R1"
    )
    assert [row["application_id"] for row in result["items"]] == ["A01", "A03"]
    assert result["items"][0]["matched_preferred"] == ["p"]
    assert result["items"][0]["evidence"]
    assert send(c, path + "/search", SEARCH, "run").json() == result
    assert send(c, path + "/search", SEARCH).json() == result
    assert database.execute("SELECT count(*) FROM app.initial_results").fetchone() == (
        1,
    )
    rid = result["result_id"]
    assert c.get(path).json()["active_result_id"] == rid
    url = f"{path}/results/{rid}"
    page = c.get(url, params={"cursor": result["next_cursor"]}).json()
    assert page["total"] == 6 and page["next_cursor"] is None
    assert [row["application_id"] for row in page["items"]] == [
        "A05",
        "A06",
        "A07",
        "A10",
    ]
    assert c.get(url, params={"cursor": "wrong"}).status_code == 422
    create_user("bob", "Bob", "test-only")
    login(c, "bob")
    assert c.get(url).status_code == c.get(criteria).status_code == 404
    assert send(c, path + "/search", SEARCH, "run").status_code == 404
    assert send(c, criteria + "/confirm", sel, "confirm").status_code == 404


def test_cancel_and_invalid_conditions(chat):
    c, path, _ = chat
    url = path + "/criteria"
    sel = propose(c, path, {"content": "SCI 논문 3편 이상 교수"})
    assert (
        send(c, url + "/confirm", sel).json()["error"]["code"]
        == "UNVERIFIABLE_REQUIRED"
    )
    assert send(c, url, {**sel, "as_of": 0}, method="PATCH").status_code == 422
    for rule in [
        {"field": "sql", "operator": "eq", "value": "x"},
        {"field": "research_field", "operator": "gte", "value": 3},
        {"field": "research_field", "operator": "eq", "value": "로봇"},
    ]:
        assert (
            send(
                c, url, {**sel, "preferred": [dict(id="k1", **rule)]}, method="PATCH"
            ).status_code
            == 422
        )
    assert send(c, url + "/cancel", sel, "cancel").status_code == 204
    assert send(c, url + "/cancel", sel, "cancel").status_code == 204
    assert c.get(url).json()["draft"] is None
    assert send(c, path + "/search", SEARCH).status_code == 409


def test_errors_and_recovery(chat, monkeypatch):
    c, path, _ = chat
    ai = MockAI()
    search = MockSearch()
    c.app.dependency_overrides[services] = lambda: FirstSearch(ai, search)

    def fail(error):
        def raise_error(*args):
            raise error

        return raise_error

    with monkeypatch.context() as m:
        m.setattr(ai, "extract", lambda *_: {"required": {}})
        assert send(c, path + "/messages", QUESTION, "id").status_code == 502
        m.setattr(ai, "extract", fail(TimeoutError()))
        assert (
            send(c, path + "/messages", QUESTION, "id").json()["error"]["code"]
            == "AI_TIMEOUT"
        )
    assert not c.get(path + "/messages").json()["items"]
    draft = send(c, path + "/messages", QUESTION, "id").json()["draft"]
    assert (
        send(
            c,
            path + "/criteria/confirm",
            {"draft_id": draft["draft_id"], "revision": 1},
        ).status_code
        == 200
    )
    first = send(c, path + "/search", SEARCH).json()
    sel = propose(
        c,
        path,
        {
            "content": "데이터베이스 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수",
            "as_of": "2026-12-31",
        },
    )
    assert send(c, path + "/criteria/confirm", sel).json()["criteria_version"] == 2
    assert send(c, path + "/search", SEARCH).status_code == 409
    second = {**SEARCH, "criteria_version": 2}
    for error, code in [
        (TimeoutError(), "SEARCH_TIMEOUT"),
        (SearchRejected(), "SQL_REJECTED"),
        (SearchUnavailable(), "SEARCH_UNAVAILABLE"),
    ]:
        with monkeypatch.context() as m:
            m.setattr(search, "search", fail(error))
            assert (
                send(c, path + "/search", second, "retry").json()["error"]["code"]
                == code
            )
            assert c.get(path).json()["active_result_id"] == first["result_id"]
    empty = send(c, path + "/search", second, "retry")
    assert empty.status_code == 201 and empty.json()["total"] == 0
    assert empty.json()["items"] == []


def test_concurrent_first_search(chat, database):
    c, path, uid = chat
    assert send(c, path + "/criteria/confirm", propose(c, path)).status_code == 200
    cid = UUID(path.split("/")[-1])
    service = FirstSearch(MockAI(), MockSearch())

    def run(_):
        try:
            return service.execute(
                uid, cid, "same", "search", Search.model_validate(SEARCH)
            )["result_id"]
        except db.InProgress:
            return None

    with ThreadPoolExecutor(max_workers=5) as pool:
        ids = set(pool.map(run, range(10)))
    ids.discard(None)
    assert len(ids) == 1
    assert database.execute("SELECT count(*) FROM app.initial_results").fetchone() == (
        1,
    )


def test_nested_alternatives_and_missing_dates():
    question = (
        "인공지능 또는 로봇 분야에서 최근 2년 내 유명학회에 1저자로 논문을 낸 교수"
    )
    criteria = Criteria.model_validate(MockAI().extract(question, date(2026, 12, 31)))
    results = MockSearch().search(criteria)
    assert [r.application_id for r in results.items] == [
        "A01",
        "A02",
        "A03",
        "A06",
        "A09",
    ]
    assert {u.application_id for u in results.unverifiable} == {"A04", "A05", "A10"}
    with pytest.raises(UnsupportedExample):
        MockSearch().search(criteria.model_copy(update={"as_of": date(2023, 12, 31)}))


def test_replace_required_and_cancel_next_draft(chat):
    c, path, _ = chat
    sel = propose(c, path)
    url = path + "/criteria"
    body = {
        **sel,
        "required": {
            "op": "and",
            "items": [
                {
                    "id": "k1",
                    "field": "research_field",
                    "operator": "eq",
                    "value": "로봇",
                }
            ],
        },
        "preferred": [
            {"id": "k2", "field": "sci_paper_count", "operator": "gte", "value": 1}
        ],
    }
    updated = send(c, url, body, method="PATCH").json()
    assert updated["unverifiable"][0]["criterion_id"] == "k2"
    assert send(c, url + "/confirm", {**sel, "revision": 2}).status_code == 200
    result = send(c, path + "/search", SEARCH).json()
    assert [r["application_id"] for r in result["items"]] == ["A02", "A04"]
    assert result["total"] == 3
    assert result["unverifiable"] == updated["unverifiable"]
    confirmed = c.get(url).json()["confirmed"]
    assert send(c, url + "/cancel", propose(c, path)).status_code == 204
    assert c.get(url).json() == {"draft": None, "confirmed": confirmed}
    assert c.get(path).json()["active_result_id"] == result["result_id"]


def test_malformed_result_never_saved_or_cached(chat, database, monkeypatch):
    c, path, _ = chat
    assert send(c, path + "/criteria/confirm", propose(c, path)).status_code == 200
    search = MockSearch()
    c.app.dependency_overrides[services] = lambda: FirstSearch(MockAI(), search)
    row = {
        "application_id": "0001",
        "matched_preferred": [],
        "evidence": [
            {"id": "e1", "title": "분야", "type": "profile", "criterion_id": "k1"}
        ],
    }
    for bad in [
        [row, row],
        [{**row, "name": "private"}],
        [{**row, "application_id": ""}],
        [{**row, "evidence": [{**row["evidence"][0], "criterion_id": "wrong"}]}],
        [{**row, "matched_preferred": ["k1"]}],
    ]:
        with monkeypatch.context() as m:
            m.setattr(search, "search", lambda _: {"items": bad, "unverifiable": []})
            response = send(c, path + "/search", SEARCH, "same")
            assert response.status_code == 502
            assert response.json()["error"]["code"] == "INVALID_SEARCH_RESPONSE"
            assert "private" not in response.text
    assert c.get(path).json()["active_result_id"] is None
    assert database.execute("SELECT count(*) FROM app.initial_results").fetchone() == (
        0,
    )
    monkeypatch.setattr(
        search, "search", lambda _: {"items": [row], "unverifiable": []}
    )
    response = send(c, path + "/search", SEARCH, "same")
    assert response.status_code == 201
    result = response.json()
    assert result["items"][0]["application_id"] == "0001"
    assert send(c, path + "/search", SEARCH, "same").json() == result
    assert c.get(path + "/results/" + result["result_id"]).json() == result


def test_legacy_mock_pages_and_replays_are_redacted(chat, database):
    from psycopg.types.json import Jsonb

    c, path, _ = chat
    assert send(c, path + "/criteria/confirm", propose(c, path)).status_code == 200
    result = send(c, path + "/search", SEARCH, "first").json()
    stored = database.execute("SELECT matches FROM app.initial_results").fetchone()[0]
    for document in (stored, result):
        for item in document["items"]:
            item["professor_id"] = item.pop("application_id")
            item["name"] = "old-placeholder"
        document["unverifiable"] = [
            {"criterion_id": "k1", "reason": "missing", "professor_id": "9"}
        ]
    database.execute("UPDATE app.initial_results SET matches=%s", (Jsonb(stored),))
    database.execute(
        "UPDATE app.criteria_requests SET response=%s WHERE operation='search'",
        (Jsonb(result),),
    )
    for response, expected_status in (
        (c.get(path + "/results/" + result["result_id"]), 200),
        (send(c, path + "/search", SEARCH, "first"), 201),
    ):
        assert response.status_code == expected_status
        assert (
            "old-placeholder" not in response.text
            and "professor_id" not in response.text
        )
        assert response.json()["items"][0]["application_id"].startswith("legacy-mock-")
        assert response.json()["unverifiable"][0]["application_id"] == "legacy-mock-9"


@pytest.mark.parametrize(
    "question,expected",
    [
        (
            "컴퓨터공학 박사이면서 최근 2년 내 유명학회에 1저자로 논문을 낸 지원자",
            {
                "A01": ["R01", "E01"],
                "A03": ["R04", "R05", "E03"],
                "A09": ["R14", "E07"],
            },
        ),
        ("산업체 경력이 5년 이상인 지원자", {"A01": ["C01"], "A08": ["C08", "C09"]}),
    ],
)
def test_fixture_round_trip(chat, question, expected):
    c, path, _ = chat
    selection = propose(c, path, {**QUESTION, "content": question})
    assert send(c, path + "/criteria/confirm", selection).status_code == 200
    result = send(c, path + "/search", {**SEARCH, "limit": 10}).json()
    saved = c.get(path + "/results/" + result["result_id"]).json()
    assert {
        r["application_id"]: [e["id"] for e in r["evidence"]] for r in saved["items"]
    } == expected


def test_confirm_or_with_unknown_branch(chat):
    c, path, _ = chat
    sel = propose(c, path, {"content": "로봇 분야 또는 SCI 논문이 있는 지원자"})
    assert send(c, path + "/criteria/confirm", sel).status_code == 200
    result = send(c, path + "/search", SEARCH).json()
    assert result["total"] == 3
    assert result["unverifiable_total"] == 7
    assert {u["criterion_id"] for u in result["unverifiable"]} == {"k2"}


def test_nested_group_requires_a_complete_path():
    a = {"field": "research_field", "operator": "eq", "value": "로봇"}
    b = {"field": "sci_paper_count", "operator": "gte", "value": 1}
    required = {
        "op": "and",
        "items": [
            {"op": "or", "items": [dict(a, id="a"), dict(b, id="b")]},
            dict(a, id="c"),
        ],
    }
    group = Criteria(as_of="2026-12-31", required=required).required
    assert group.can_match({"b"})
    assert not group.can_match({"a", "b"})
    assert not group.can_match({"b", "c"})
