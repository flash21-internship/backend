"""Exercise B's integration boundary without loading C or contacting D."""

import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.first_search.contracts import Extractor, SearchService
from app.first_search.mocks import MockAI, MockSearch
from app.main import create_app

ORIGIN = "https://test.example"
QUERY = {"criteria_version": 1, "scope": {"type": "initial"}, "limit": 1}


def test_backend_selection(monkeypatch):
    monkeypatch.setitem(sys.modules, "app.search.service", None)
    monkeypatch.delenv("FIRST_SEARCH_BACKEND", raising=False)
    flow = create_app().state.first_search
    assert isinstance(flow.ai, MockAI)
    assert isinstance(flow.search, MockSearch)
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "database")
    with pytest.raises(RuntimeError, match="C-05"):
        create_app()
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "typo")
    with pytest.raises(ValueError, match="FIRST_SEARCH_BACKEND"):
        create_app()


@pytest.fixture
def backend(monkeypatch):
    provider = Mock(spec=SearchService)
    provider.unavailable.return_value = []
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "database")
    monkeypatch.setitem(
        sys.modules,
        "app.search.service",
        SimpleNamespace(DatabaseSearch=lambda: provider),
    )
    return provider


def post(client, path, body, key=None):
    return client.post(
        path, json=body, headers={"Idempotency-Key": key or str(uuid4())}
    )


def login(client):
    response = client.post(
        "/api/auth/login", json={"username": "alice", "password": "test-only"}
    )
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]


def confirm(client, path):
    response = post(
        client,
        path + "/messages",
        {"content": "인공지능 분야 지원자를 찾아줘.", "as_of": "2026-12-31"},
    )
    draft = response.json()["draft"]
    return post(
        client,
        path + "/criteria/confirm",
        {"draft_id": draft["draft_id"], "revision": draft["revision"]},
    ).json()["criteria_version"]


def setup_search(client):
    login(client)
    cid = post(client, "/api/conversations", {}).json()["conversation_id"]
    path = f"/api/conversations/{cid}"
    assert confirm(client, path) == 1
    return path


def browser(**kwargs):
    return TestClient(create_app(**kwargs), base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_database_source_survives_restart_and_replay(database, backend, monkeypatch):
    extractor = Mock(spec=Extractor)
    extractor.extract.side_effect = MockAI().extract
    backend.search.side_effect = [
        TimeoutError(),
        {
            "items": [
                {
                    "application_id": ref,
                    "matched_preferred": [],
                    "evidence": [
                        {
                            "id": ref,
                            "type": "profile",
                            "criterion_id": "k1",
                            "title": "분야",
                        }
                    ],
                }
                for ref in ("001", "002")
            ],
            "unverifiable": [],
        },
    ]
    with browser(extractor=extractor) as client:
        path = setup_search(client)
        extractor.extract.assert_called_once()
        url = path + "/search"
        failure = post(client, url, QUERY, "run")
        assert failure.status_code == 504
        assert failure.json()["error"]["code"] == "SEARCH_TIMEOUT"
        result = post(client, url, QUERY, "run").json()
        assert result["source"] == "database"
        assert result["items"][0]["application_id"] == "001"
        assert backend.search.call_count == 2

    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "mock")
    with browser() as client:
        login(client)
        assert post(client, url, QUERY, "run").json() == result
        assert post(client, url, QUERY).json() == result
        page = client.get(
            path + "/results/" + result["result_id"],
            params={"cursor": result["next_cursor"]},
        ).json()
        assert page["source"] == "database"
        assert page["items"][0]["application_id"] == "002"
        version = confirm(client, path)
        fresh = post(client, url, {**QUERY, "criteria_version": version}).json()
        assert fresh["source"] == "mock"
        assert fresh["label"] == "R2"


def test_new_confirmation_during_search_discards_stale_response(database, backend):
    started, release = Event(), Event()

    def slow_search(criteria):
        started.set()
        assert release.wait(10)
        return {"items": [], "unverifiable": []}

    backend.search.side_effect = slow_search
    with browser() as client, ThreadPoolExecutor(max_workers=1) as pool:
        path = setup_search(client)
        pending = pool.submit(post, client, path + "/search", QUERY, "run")
        try:
            assert started.wait(5)
            for key in ("run", "different"):
                duplicate = post(client, path + "/search", QUERY, key)
                assert duplicate.status_code == 409
                assert duplicate.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
            assert confirm(client, path) == 2
        finally:
            release.set()
        stale = pending.result()
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_VERSION"
        backend.search.assert_called_once()
        assert client.get(path).json()["active_result_id"] is None
        assert database.execute(
            "SELECT count(*) FROM app.initial_results"
        ).fetchone() == (0,)
        fresh = post(client, path + "/search", {**QUERY, "criteria_version": 2}, "run")
        assert fresh.status_code == 201
        assert fresh.json()["label"] == "R1"


def test_enabling_database_keeps_previous_mock_snapshot(database, backend, monkeypatch):
    with monkeypatch.context() as settings:
        settings.setenv("FIRST_SEARCH_BACKEND", "mock")
        with browser() as client:
            path = setup_search(client)
            result = post(client, path + "/search", QUERY).json()
            assert result["source"] == "mock"

    with browser() as client:
        login(client)
        assert post(client, path + "/search", QUERY).json() == result
        backend.search.assert_not_called()
