"""AI 서버 연결. 실제 모델은 부르지 않는다."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event

import httpx
import pytest

from app.first_search.ai import AIUnavailable, RemoteAI
from app.first_search.mocks import MockAI
from app.first_search.providers import build_first_search
from tests.first_search.test_providers import browser, login, post

RULE = {"id": "k1", "field": "research_field", "operator": "eq", "value": "로봇"}
FOUND = {"required": {"op": "and", "items": [RULE]}, "preferred": [], "notice": "'친절한' 조건은 넣지 못했습니다."}
DAY = date(2026, 12, 31)


def answer(monkeypatch, status=200, body=None, error=None):
    def reply(url, **kwargs):
        if error:
            raise error
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", reply)


def test_extractor_selection(monkeypatch):
    monkeypatch.delenv("FIRST_SEARCH_BACKEND", raising=False)
    for value, kind in (("", MockAI), ("ai", RemoteAI)):
        monkeypatch.setenv("FIRST_SEARCH_EXTRACTOR", value)
        assert isinstance(build_first_search().ai, kind)
    monkeypatch.setenv("FIRST_SEARCH_EXTRACTOR", "typo")
    with pytest.raises(ValueError, match="FIRST_SEARCH_EXTRACTOR"):
        build_first_search()


def test_failures_are_told_apart(monkeypatch):
    cases = [
        (dict(error=httpx.ConnectError("x")), AIUnavailable),
        (dict(error=httpx.ConnectTimeout("x")), AIUnavailable),
        (dict(status=503), AIUnavailable),
        (dict(error=httpx.ReadTimeout("x")), TimeoutError),
        (dict(status=504), TimeoutError),
        (dict(status=502), ValueError),
        (dict(body=[]), ValueError),
    ]
    for reply, error in cases:
        answer(monkeypatch, **reply)
        with pytest.raises(error):
            RemoteAI().extract("로봇", DAY)


def test_notice_reaches_the_chat(database, monkeypatch):
    with browser(extractor=RemoteAI()) as client:
        login(client)
        path = "/api/conversations/" + post(client, "/api/conversations", {}).json()["conversation_id"]
        send = lambda text, key: post(client, path + "/messages", {"content": text, "as_of": "2026-12-31"}, key)

        answer(monkeypatch, error=httpx.ConnectError("x"))
        assert send("친절한 로봇 전공자", "a").json()["error"]["code"] == "AI_UNAVAILABLE"
        assert client.get(path + "/messages").json()["items"] == []

        answer(monkeypatch, body=FOUND)
        first = send("친절한 로봇 전공자", "a").json()
        assert first["draft"]["required"]["items"][0]["value"] == "로봇"
        assert "친절한" in first["assistant_content"]

        # 조건이 없는 말에도 답하고, 이미 있던 초안은 그대로 둔다.
        answer(monkeypatch, body={"required": None, "preferred": [], "notice": "지원자를 찾는 질문을 해 주세요."})
        second = send("안녕", "b").json()
        assert (second["draft"], second["intent"]) == (None, None)
        assert send("안녕", "b").json() == second
        assert client.get(path + "/criteria").json()["draft"] == first["draft"]
        history = client.get(path + "/messages").json()["items"]
        assert [m["content"] for m in history if m["role"] == "assistant"] == [
            first["assistant_content"],
            "지원자를 찾는 질문을 해 주세요.",
        ]


def test_conversation_is_not_locked_while_the_model_runs(database):
    started, release = Event(), Event()

    class Slow:
        def extract(self, content, as_of):
            if content != "느린 질문":
                return None
            started.set()
            assert release.wait(10)
            return {"as_of": as_of, **FOUND}

    with browser(extractor=Slow()) as client, ThreadPoolExecutor(1) as pool:
        login(client)
        path = "/api/conversations/" + post(client, "/api/conversations", {}).json()["conversation_id"]
        url = path + "/messages"
        pending = pool.submit(post, client, url, {"content": "느린 질문"}, "slow")
        try:
            assert started.wait(5)
            # 같은 키의 재시도는 모델을 다시 부르지 않고, 다른 메시지는 기다리지 않는다.
            assert post(client, url, {"content": "느린 질문"}, "slow").json()["error"]["code"] == "REQUEST_IN_PROGRESS"
            assert post(client, url, {"content": "다른 말"}).status_code == 201
        finally:
            release.set()
        assert pending.result().status_code == 201
