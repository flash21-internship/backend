from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.errors import ErrorDetail
from app.api.routers import health
from app.main import create_app


@pytest.fixture
def client():
    app = create_app()

    @app.get("/test")
    def example(value: int):
        if value == 0:
            raise HTTPException(
                401, detail="private", headers={"WWW-Authenticate": "Bearer"}
            )
        if value == 1:
            raise HTTPException(
                409, detail=ErrorDetail(code="CONFLICT", message="충돌")
            )
        raise RuntimeError("private")

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_unique_server_request_ids(client, monkeypatch):
    monkeypatch.setattr(health, "db_ok", lambda: True)
    monkeypatch.setattr(health, "ai_ok", lambda: False)
    response = client.get("/api/status", headers={"X-Request-ID": "caller"})
    assert response.status_code == 200
    assert response.json() == {"db": True, "ai": False}
    first = UUID(response.headers["X-Request-ID"])
    second = UUID(client.get("/api/health").headers["X-Request-ID"])
    assert first.version == second.version == 4
    assert first != second


@pytest.mark.parametrize(
    "method,path,status,code",
    [
        ("GET", "/api/missing", 404, "NOT_FOUND"),
        ("POST", "/api/health", 405, "METHOD_NOT_ALLOWED"),
        ("GET", "/test?value=private", 422, "INVALID_INPUT"),
        ("GET", "/test?value=0", 401, "HTTP_401"),
        ("GET", "/test?value=1", 409, "CONFLICT"),
        ("GET", "/test?value=2", 500, "INTERNAL_ERROR"),
    ],
)
def test_errors(client, method, path, status, code):
    response = client.request(method, path)
    assert response.status_code == status
    assert "private" not in response.text
    body = response.json()
    assert body["request_id"] == response.headers["X-Request-ID"]
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    assert body["error"]["retryable"] is False
    if status == 405:
        assert "GET" in response.headers["Allow"]
    if status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"


def test_openapi(client):
    assert client.get("/api/docs").status_code == 200
    spec = client.get("/api/openapi.json").json()
    for path, example in [
        ("/api/health", {"status": "ok"}),
        ("/api/status", {"db": True, "ai": False}),
    ]:
        responses = spec["paths"][path]["get"]["responses"]
        for key in ("200", "default"):
            assert "X-Request-ID" in responses[key]["headers"]
            ref = responses[key]["content"]["application/json"]["schema"]["$ref"]
            schema = spec["components"]["schemas"][ref.split("/")[-1]]
            if key == "200":
                assert example in schema["examples"]
            else:
                assert schema["examples"][0]["error"]["code"] == "NOT_FOUND"
