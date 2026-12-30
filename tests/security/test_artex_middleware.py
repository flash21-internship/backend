"""FastAPI middleware integration tests for ``app.security.middleware``."""

import asyncio
import json
from uuid import UUID

from argon2 import PasswordHasher
from fastapi import Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.main import create_app


def _make_client(**env_overrides) -> TestClient:
    app = create_app()

    @app.get("/api/admin/ping")
    def admin_ping():
        return {"ok": True}

    @app.post("/api/documents/upload")
    async def upload_doc(request: Request):
        await request.body()
        return {"ok": True}

    @app.post("/api/echo")
    async def echo(request: Request):
        await request.body()
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False, **env_overrides)


def test_decoy_probe_and_encoded_decoy_return_404_and_auto_block_ip():
    with _make_client() as client:
        first = client.get("/.env")
        assert first.status_code == 404
        assert UUID(first.headers["X-Request-ID"]).version == 4

        second = client.get("/api/health")
        assert second.status_code == 403
        assert second.headers["retry-after"] == "3600"
        assert second.headers["cache-control"] == "no-store"
        assert second.headers["x-content-type-options"] == "nosniff"
        assert second.headers["x-frame-options"] == "DENY"
        assert second.headers["referrer-policy"] == "strict-origin-when-cross-origin"
        assert UUID(second.headers["X-Request-ID"]).version == 4

        # Deterministic refusal body across routes
        third = client.get("/api/status")
        assert third.status_code == 403
        assert third.json() == second.json()

    # Percent-encoded decoy variants cannot bypass the decoy trap
    for encoded in ("/.%65nv", "/%77p-login.php"):
        with _make_client() as client:
            assert client.get(encoded).status_code == 404
            assert client.get("/api/health").status_code == 403


def test_nemesiis_xp_header_webshells_and_framework_uas():
    with _make_client() as client:
        xp = client.get("/api/health", headers={"X-P": "TVqQAAMAAAA="})
        assert xp.status_code == 403
        assert xp.headers["retry-after"] == "3600"

    for path in ("/wdeadbeef.aspx", "/inject_memshell.aspx"):
        with _make_client() as client:
            res = client.get(path)
            assert res.status_code == 403
            assert res.headers["retry-after"] == "3600"
            assert client.get("/api/health").status_code == 403

    with _make_client() as client:
        for ua in ("artex/1.0", "4.R.T.3.X/1.0", "Cyb3rStr1k3AI/2.0"):
            res = client.get("/api/health", headers={"User-Agent": ua})
            assert res.status_code == 403
            assert res.headers["retry-after"] == "3600"

    with _make_client() as client:
        for ua in ("ArtexeAtlasBot/1.0", "SmartExchange/1.0"):
            res = client.get("/api/health", headers={"User-Agent": ua})
            assert res.status_code == 200
            assert res.headers["x-frame-options"] == "DENY"
            assert res.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_traversal_waf_evasion_smuggling_hpp_and_content_length():
    with _make_client() as client:
        # Legitimate query values containing encoded slashes or dots are allowed
        assert client.get("/api/health?q=AI%2FML").status_code == 200
        assert client.get("/api/health?q=a..b").status_code == 200
        assert client.get("/api/health?p=..%252fetc/passwd").status_code == 400
        assert client.get("/%2e%2e/etc/passwd").status_code == 400
        assert client.get("/api/health?limit=1&limit=100").status_code == 400
        assert (
            client.post(
                "/api/echo",
                content=b"{}",
                headers={"Content-Type": "application/json; charset=ibm037"},
            ).status_code
            == 415
        )
        assert (
            client.post(
                "/api/echo",
                content=b"{}",
                headers={"Content-Type": 'application/json; charset="utf-8"'},
            ).status_code
            == 415
        )
        assert (
            client.post(
                "/api/echo",
                content=b"{}",
                headers={"Content-Type": "application/json; foo=bar"},
            ).status_code
            == 415
        )
        assert (
            client.post(
                "/api/echo",
                content=b"{}",
                headers={"Content-Type": "application/json; charset=utf-8"},
            ).status_code
            == 200
        )

    # CL+TE smuggling and duplicate Content-Length
    with _make_client() as client:
        assert (
            client.post(
                "/api/echo",
                content=b"{}",
                headers={
                    "Content-Length": "2",
                    "Transfer-Encoding": "chunked",
                },
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/echo",
                headers=[("Content-Length", "2"), ("Content-Length", "2")],
            ).status_code
            == 400
        )

    # Negative / oversized Content-Length, chunked body cap, and /api/documents upload exception
    with _make_client() as client:
        assert (
            client.post(
                "/api/echo",
                headers={"Content-Length": "-1"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/echo",
                headers={"Content-Length": "100000"},
            ).status_code
            == 413
        )

        def oversized_chunks():
            for _ in range(10):
                yield b"a" * 8000

        chunked = client.post(
            "/api/echo",
            content=oversized_chunks(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert chunked.status_code == 413
        assert UUID(chunked.headers["X-Request-ID"]).version == 4

        assert (
            client.post(
                "/api/documents/upload",
                content=b"x" * 70_000,
                headers={"Content-Type": "application/octet-stream"},
            ).status_code
            == 200
        )


def test_sse_stream_slot_held_for_full_stream_lifetime(monkeypatch):
    monkeypatch.setenv("ARTEX_MAX_SSE_PER_IP", "1")
    app = create_app()
    started = asyncio.Event()
    release = asyncio.Event()

    @app.get("/api/events")
    async def events():
        async def gen():
            yield b"data: hello\n\n"
            started.set()
            await release.wait()
            yield b"data: bye\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def _run_asgi_get(path: str, client_ip: str = "203.0.113.88"):
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "client": (client_ip, 12345),
            "server": ("testserver", 80),
        }
        messages = []
        sent_body = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            messages.append(msg)
            if msg["type"] == "http.response.body" and not msg.get("more_body", False):
                disconnected.set()

        await app(scope, receive, send)
        start = next(m for m in messages if m["type"] == "http.response.start")
        headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
        return start["status"], headers

    async def scenario():
        first_task = asyncio.create_task(_run_asgi_get("/api/events"))
        await asyncio.wait_for(started.wait(), timeout=2.0)

        # While stream #1 is still open, stream #2 from the same IP gets 503
        status2, headers2 = await _run_asgi_get("/api/events")
        assert status2 == 503
        assert headers2["retry-after"] == "3600"

        release.set()
        status1, _ = await first_task
        assert status1 == 200

        # Once stream #1 closes, the slot is released and a new stream succeeds
        status3, _ = await _run_asgi_get("/api/events")
        assert status3 == 200

    asyncio.run(scenario())


def test_404_burst_and_ua_rotation_throttle(monkeypatch):
    monkeypatch.setenv("ARTEX_PROBE_BURST_LIMIT", "3")
    with _make_client() as client:
        assert client.get("/api/nope-1").status_code == 404
        assert client.get("/api/nope-2").status_code == 404
        assert client.get("/api/nope-3").status_code == 404
        blocked = client.get("/api/health")
        assert blocked.status_code == 403
        assert blocked.headers["retry-after"] == "3600"

    # Default (opt-in = 0) does not lock out shared NAT/proxy IPs on UA diversity
    monkeypatch.delenv("ARTEX_PROBE_BURST_LIMIT", raising=False)
    monkeypatch.delenv("ARTEX_MAX_DISTINCT_UAS_PER_IP", raising=False)
    with _make_client() as client:
        for i in range(6):
            assert (
                client.get(
                    "/api/health", headers={"User-Agent": f"Browser-{i}"}
                ).status_code
                == 200
            )

    # When opted in, UA rotation throttles with 429 WITHOUT banning subsequent requests
    monkeypatch.setenv("ARTEX_MAX_DISTINCT_UAS_PER_IP", "4")
    with _make_client() as client:
        for i in range(3):
            assert (
                client.get("/api/health", headers={"User-Agent": f"UA-{i}"}).status_code
                == 200
            )
        rotated = client.get("/api/health", headers={"User-Agent": "UA-3"})
        assert rotated.status_code == 429
        assert rotated.headers["retry-after"] == "3600"
        assert (
            client.get("/api/health", headers={"User-Agent": "UA-3"}).status_code == 200
        )


def test_host_allowlist_trust_proxy_hops_xff_warning_login_peer_no_store_and_disable_docs(
    monkeypatch, caplog
):
    monkeypatch.setenv("ARTEX_ALLOWED_HOSTS", "allowed.example")
    with _make_client(base_url="https://allowed.example") as client:
        assert client.get("/api/health").status_code == 200
        assert (
            client.get("/api/health", headers={"Host": "evil.example"}).status_code
            == 421
        )

    monkeypatch.delenv("ARTEX_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("ARTEX_TRUST_PROXY", "0")
    with caplog.at_level("WARNING", logger="app.security.middleware"):
        with _make_client() as client:
            assert (
                client.get(
                    "/.env", headers={"X-Forwarded-For": "198.51.100.9"}
                ).status_code
                == 404
            )
            assert (
                client.get(
                    "/api/health", headers={"X-Forwarded-For": "198.51.100.10"}
                ).status_code
                == 403
            )
    assert any("ARTEX_TRUST_PROXY=0" in rec.message for rec in caplog.records)

    monkeypatch.setenv("ARTEX_TRUST_PROXY", "1")
    monkeypatch.setenv("ARTEX_TRUSTED_PROXY_HOPS", "2")
    with _make_client() as client:
        assert (
            client.get(
                "/.env",
                headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.50, 10.0.0.5"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/health",
                headers={"X-Forwarded-For": "2.2.2.2, 203.0.113.50, 10.0.0.6"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/health",
                headers={"X-Forwarded-For": "203.0.113.51, 10.0.0.5"},
            ).status_code
            == 200
        )
    monkeypatch.delenv("ARTEX_TRUSTED_PROXY_HOPS", raising=False)

    # Verify /api/auth/login uses proxied peer IP when ARTEX_TRUST_PROXY=1
    origin = "https://demo.example"
    accounts = json.dumps(
        [
            {
                "username": "alice",
                "user_id": "u1",
                "display_name": "Alice",
                "password_hash": PasswordHasher().hash("fixture-only"),
            }
        ]
    )
    monkeypatch.setenv("AUTH_BACKEND", "memory")
    monkeypatch.setenv("AUTH_USERS_JSON", accounts)
    monkeypatch.setenv("AUTH_ORIGIN", origin)
    monkeypatch.setenv("ARTEX_TRUST_PROXY", "1")
    with _make_client(base_url=origin, headers={"Origin": origin}) as client:
        seen_peers: list[str] = []
        orig_login = client.app.state.auth.login

        def spy_login(username, password, current, *, peer):
            seen_peers.append(peer)
            return orig_login(username, password, current, peer=peer)

        monkeypatch.setattr(client.app.state.auth, "login", spy_login)
        res = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "fixture-only"},
            headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77"},
        )
        assert res.status_code == 200
        assert seen_peers == ["198.51.100.77"]

    monkeypatch.delenv("ARTEX_TRUST_PROXY", raising=False)
    monkeypatch.setenv("ARTEX_DISABLE_DOCS", "1")
    with _make_client() as client:
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/openapi.json").status_code == 404
        admin_res = client.get("/api/admin/ping")
        assert admin_res.status_code == 200
        assert admin_res.headers["cache-control"] == "no-store"
        assert admin_res.headers["x-content-type-options"] == "nosniff"
