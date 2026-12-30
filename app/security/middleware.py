"""FastAPI/Starlette middleware integration for ``ArtexGuard``."""

from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.security.artex_guard import (
    ArtexGuard,
    IdempotencyGuard,
    normalize_ip,
    requires_no_store,
    validate_content_length,
)

DEFAULT_MAX_BODY_BYTES = 65_536
DEFAULT_UPLOAD_MAX_BODY_BYTES = 20 * 1024 * 1024


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float, *, minimum: float = 0.1) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, float(raw.strip()))
    except ValueError:
        return default


def _env_hosts(name: str) -> frozenset[str] | None:
    raw = os.getenv(name)
    if not raw or not raw.strip():
        return None
    hosts = frozenset(part.strip().lower() for part in raw.split(",") if part.strip())
    return hosts or None


@dataclass(frozen=True)
class ArtexGuardConfig:
    """Environment-driven settings for ``ArtexGuard`` middleware."""

    allowed_hosts: frozenset[str] | None = None
    ban_retry_after_sec: int = 3600
    probe_window_sec: float = 30.0
    probe_burst_limit: int = 15
    api_rate_window_sec: float = 60.0
    api_rate_limit: int = 120
    max_distinct_uas_per_ip: int = 4
    ua_window_sec: float = 300.0
    max_sse_per_ip: int = 10
    block_hpp: bool = True
    exempt_loopback: bool = True
    trust_proxy: bool = False
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    upload_max_body_bytes: int = DEFAULT_UPLOAD_MAX_BODY_BYTES
    db_path: str | None = None

    @classmethod
    def from_env(cls) -> ArtexGuardConfig:
        db_raw = os.getenv("ARTEX_GUARD_DB_PATH")
        return cls(
            allowed_hosts=_env_hosts("ARTEX_ALLOWED_HOSTS"),
            ban_retry_after_sec=_env_int("ARTEX_BAN_RETRY_AFTER_SEC", 3600),
            probe_window_sec=_env_float("ARTEX_PROBE_WINDOW_SEC", 30.0),
            probe_burst_limit=_env_int("ARTEX_PROBE_BURST_LIMIT", 15),
            api_rate_window_sec=_env_float("ARTEX_API_RATE_WINDOW_SEC", 60.0),
            api_rate_limit=_env_int("ARTEX_API_RATE_LIMIT", 120),
            max_distinct_uas_per_ip=_env_int("ARTEX_MAX_DISTINCT_UAS_PER_IP", 4),
            ua_window_sec=_env_float("ARTEX_UA_WINDOW_SEC", 300.0),
            max_sse_per_ip=_env_int("ARTEX_MAX_SSE_PER_IP", 10),
            block_hpp=_env_bool("ARTEX_BLOCK_HPP", True),
            exempt_loopback=_env_bool("ARTEX_EXEMPT_LOOPBACK", True),
            trust_proxy=_env_bool("ARTEX_TRUST_PROXY", False),
            max_body_bytes=_env_int("ARTEX_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES),
            upload_max_body_bytes=_env_int(
                "ARTEX_UPLOAD_MAX_BODY_BYTES", DEFAULT_UPLOAD_MAX_BODY_BYTES
            ),
            db_path=db_raw.strip() if db_raw and db_raw.strip() else None,
        )

    def build_guard(self) -> ArtexGuard:
        return ArtexGuard(
            probe_window_sec=self.probe_window_sec,
            probe_burst_limit=self.probe_burst_limit,
            api_rate_window_sec=self.api_rate_window_sec,
            api_rate_limit=self.api_rate_limit,
            max_sse_per_ip=self.max_sse_per_ip,
            exempt_loopback=self.exempt_loopback,
            allowed_hosts=self.allowed_hosts,
            ban_retry_after_sec=self.ban_retry_after_sec,
            max_distinct_uas_per_ip=self.max_distinct_uas_per_ip,
            ua_window_sec=self.ua_window_sec,
            block_hpp=self.block_hpp,
            db_path=self.db_path,
        )


def docs_disabled_from_env() -> bool:
    return _env_bool("ARTEX_DISABLE_DOCS", False)


def extract_client_ip(request: Request, *, trust_proxy: bool = False) -> str:
    """Resolve canonical client IP without trusting spoofable X-Forwarded-For by default.

    When behind a single trusted reverse proxy (Nginx ``$proxy_add_x_forwarded_for``),
    the rightmost entry is the peer IP observed by the proxy and cannot be spoofed by
    the client prepending fake addresses.
    """
    if trust_proxy:
        xff = request.headers.get("x-forwarded-for", "")
        hops = [part.strip() for part in xff.split(",") if part.strip()]
        if hops:
            return normalize_ip(hops[-1])
    peer = request.client.host if request.client else ""
    return normalize_ip(peer)


def raw_request_target(request: Request) -> str:
    """Return raw ASGI path + query string before Starlette URL normalization."""
    raw_path_bytes = request.scope.get("raw_path")
    if isinstance(raw_path_bytes, (bytes, bytearray)) and raw_path_bytes:
        raw_path = raw_path_bytes.decode("latin-1")
    else:
        raw_path = str(request.scope.get("path", "/"))
    qs_bytes = request.scope.get("query_string", b"")
    qs = (
        qs_bytes.decode("latin-1")
        if isinstance(qs_bytes, (bytes, bytearray))
        else str(qs_bytes)
    )
    return f"{raw_path}?{qs}" if qs else raw_path


def _scope_headers_dict(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_k, raw_v in request.scope.get("headers", ()):
        key = raw_k.decode("latin-1").strip().lower()
        val = raw_v.decode("latin-1")
        if key in headers:
            headers[key] = f"{headers[key]}, {val}"
        else:
            headers[key] = val
    return headers


def _guard_json_response(
    status_code: int,
    code: str,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    # Deterministic JSON body across routes (no random per-request fields) so
    # ARTEX TargetHealthTracker computes an identical refusal hash.
    out_headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        **(headers or {}),
    }
    return JSONResponse(
        content={
            "error": {
                "code": code.upper(),
                "message": message or code,
                "retryable": status_code in (429, 503),
            }
        },
        status_code=status_code,
        headers=out_headers,
    )


def _is_stream_path(path_only: str) -> bool:
    return path_only == "/events" or path_only.startswith(("/events/", "/api/events"))


def install_artex_guard(
    app: FastAPI,
    *,
    guard: ArtexGuard | None = None,
    config: ArtexGuardConfig | None = None,
) -> ArtexGuard:
    """Attach ``ArtexGuard`` HTTP middleware and state to a FastAPI app.

    Register this BEFORE the outermost ``request_id`` middleware so ``X-Request-ID``
    is stamped on both normal and guard-blocked responses.
    """
    cfg = config or ArtexGuardConfig.from_env()
    active_guard = guard or cfg.build_guard()
    app.state.artex_guard = active_guard
    app.state.artex_config = cfg
    app.state.idempotency_guard = IdempotencyGuard()

    @app.middleware("http")
    async def artex_guard_middleware(request: Request, call_next):
        client_ip = extract_client_ip(request, trust_proxy=cfg.trust_proxy)
        raw_target = raw_request_target(request)
        path_only = raw_target.split("?", 1)[0]

        if len(request.headers.getlist("content-length")) > 1:
            active_guard.record_probe_hit(client_ip, path_only)
            return _guard_json_response(400, "request_smuggling", "Bad request")

        body_limit = (
            cfg.upload_max_body_bytes
            if path_only.startswith("/api/documents")
            else cfg.max_body_bytes
        )
        try:
            validate_content_length(
                request.headers.get("content-length"), max_bytes=body_limit
            )
        except ValueError as exc:
            if "exceeds limit" in str(exc):
                return _guard_json_response(
                    413, "payload_too_large", "Request body exceeds limit"
                )
            active_guard.record_probe_hit(client_ip, path_only)
            return _guard_json_response(
                400, "invalid_content_length", "Invalid Content-Length"
            )

        decision = active_guard.inspect_request(
            client_ip=client_ip,
            raw_path=raw_target,
            method=request.method,
            headers=_scope_headers_dict(request),
        )
        if not decision.allowed:
            return _guard_json_response(
                decision.status_code,
                decision.code,
                decision.message,
                headers=dict(decision.headers),
            )

        is_stream = _is_stream_path(path_only)
        if is_stream and not active_guard.acquire_stream_slot(client_ip):
            return _guard_json_response(
                503,
                "stream_limit_exceeded",
                "Too many concurrent streams",
                headers={"Retry-After": str(cfg.ban_retry_after_sec)},
            )

        try:
            response = await call_next(request)
        finally:
            if is_stream:
                active_guard.release_stream_slot(client_ip)

        if response.status_code == 404:
            active_guard.record_probe_hit(client_ip, path_only)

        if "x-powered-by" in response.headers:
            del response.headers["x-powered-by"]
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if requires_no_store(path_only):
            response.headers["Cache-Control"] = "no-store"

        return response

    return active_guard
