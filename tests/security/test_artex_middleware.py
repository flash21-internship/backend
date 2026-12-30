"""FastAPI middleware integration tests for ``app.security.middleware``."""

from uuid import UUID

from fastapi.testclient import TestClient

from app.main import create_app


def _make_client(**env_overrides) -> TestClient:
    app = create_app()

    @app.get("/api/admin/ping")
    def admin_ping():
        return {"ok": True}

    @app.post("/api/documents/upload")
    def upload_doc():
        return {"ok": True}

    @app.post("/api/echo")
    def echo():
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False, **env_overrides)


def test_decoy_probe_returns_404_and_auto_blocks_ip():
    with _make_client() as client:
        first = client.get("/.env")
        assert first.status_code == 404
        assert UUID(first.headers["X-Request-ID"]).version == 4

        second = client.get("/api/health")
        assert second.status_code == 403
        assert second.headers["retry-after"] == "3600"
        assert second.headers["cache-control"] == "no-store"
        assert second.headers["x-content-type-options"] == "nosniff"
        assert UUID(second.headers["X-Request-ID"]).version == 4

        # Deterministic refusal body across routes
        third = client.get("/api/status")
        assert third.status_code == 403
        assert third.json() == second.json()


def test_nemesiis_xp_header_and_framework_uas():
    with _make_client() as client:
        xp = client.get("/api/health", headers={"X-P": "TVqQAAMAAAA="})
        assert xp.status_code == 403
        assert xp.headers["retry-after"] == "3600"

    with _make_client() as client:
        for ua in ("artex/1.0", "4.R.T.3.X/1.0", "Cyb3rStr1k3AI/2.0"):
            res = client.get("/api/health", headers={"User-Agent": ua})
            assert res.status_code == 403
            assert res.headers["retry-after"] == "3600"

    with _make_client() as client:
        for ua in ("ArtexeAtlasBot/1.0", "SmartExchange/1.0"):
            res = client.get("/api/health", headers={"User-Agent": ua})
            assert res.status_code == 200


def test_traversal_waf_evasion_hpp_and_content_length():
    with _make_client() as client:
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

    # Negative / oversized Content-Length and /api/documents upload exception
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
        assert (
            client.post(
                "/api/documents/upload",
                content=b"x" * 70_000,
                headers={"Content-Type": "application/octet-stream"},
            ).status_code
            == 200
        )


def test_404_burst_and_ua_rotation_auto_block(monkeypatch):
    monkeypatch.setenv("ARTEX_PROBE_BURST_LIMIT", "3")
    with _make_client() as client:
        assert client.get("/api/nope-1").status_code == 404
        assert client.get("/api/nope-2").status_code == 404
        assert client.get("/api/nope-3").status_code == 404
        blocked = client.get("/api/health")
        assert blocked.status_code == 403
        assert blocked.headers["retry-after"] == "3600"

    monkeypatch.delenv("ARTEX_PROBE_BURST_LIMIT", raising=False)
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


def test_host_allowlist_trust_proxy_no_store_and_disable_docs(monkeypatch):
    monkeypatch.setenv("ARTEX_ALLOWED_HOSTS", "allowed.example")
    with _make_client(base_url="https://allowed.example") as client:
        assert client.get("/api/health").status_code == 200
        assert (
            client.get("/api/health", headers={"Host": "evil.example"}).status_code
            == 421
        )

    monkeypatch.delenv("ARTEX_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("ARTEX_TRUST_PROXY", "0")
    with _make_client() as client:
        # Untrusted X-Forwarded-For is ignored; blocking /.env blocks "testclient" itself
        assert (
            client.get("/.env", headers={"X-Forwarded-For": "198.51.100.9"}).status_code
            == 404
        )
        assert (
            client.get(
                "/api/health", headers={"X-Forwarded-For": "198.51.100.10"}
            ).status_code
            == 403
        )

    monkeypatch.setenv("ARTEX_TRUST_PROXY", "1")
    with _make_client() as client:
        # Rightmost XFF entry is the proxy-observed peer IP (spoofed left entry cannot bypass)
        assert (
            client.get(
                "/.env", headers={"X-Forwarded-For": "1.1.1.1, 203.0.113.50"}
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/health", headers={"X-Forwarded-For": "2.2.2.2, 203.0.113.50"}
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/health", headers={"X-Forwarded-For": "203.0.113.51"}
            ).status_code
            == 200
        )

    monkeypatch.delenv("ARTEX_TRUST_PROXY", raising=False)
    monkeypatch.setenv("ARTEX_DISABLE_DOCS", "1")
    with _make_client() as client:
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/openapi.json").status_code == 404
        admin_res = client.get("/api/admin/ping")
        assert admin_res.status_code == 200
        assert admin_res.headers["cache-control"] == "no-store"
        assert admin_res.headers["x-content-type-options"] == "nosniff"
