"""FastAPI/Starlette pure-ASGI middleware integration for ``ArtexGuard``."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import unquote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders

from app.security.artex_guard import (
    ArtexGuard,
    IdempotencyGuard,
    normalize_ip,
    requires_no_store,
    validate_content_length,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_BODY_BYTES = 65_536
DEFAULT_UPLOAD_MAX_BODY_BYTES = 20 * 1024 * 1024

_WEBSHELL_RE = re.compile(r"(?i)(?:inject_memshell\.aspx|/w[0-9a-f]{8}\.aspx(?:\?|$))")


class PayloadTooLargeError(Exception):
    """Raised when a streamed/chunked request body exceeds the configured byte limit."""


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
    max_distinct_uas_per_ip: int = 0
    ua_window_sec: float = 300.0
    ua_rotation_ban: bool = False
    max_sse_per_ip: int = 10
    block_hpp: bool = True
    exempt_loopback: bool = True
    trust_proxy: bool = False
    trusted_proxy_hops: int = 1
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
            max_distinct_uas_per_ip=_env_int(
                "ARTEX_MAX_DISTINCT_UAS_PER_IP", 0, minimum=0
            ),
            ua_window_sec=_env_float("ARTEX_UA_WINDOW_SEC", 300.0),
            ua_rotation_ban=_env_bool("ARTEX_UA_ROTATION_BAN", False),
            max_sse_per_ip=_env_int("ARTEX_MAX_SSE_PER_IP", 10),
            block_hpp=_env_bool("ARTEX_BLOCK_HPP", True),
            exempt_loopback=_env_bool("ARTEX_EXEMPT_LOOPBACK", True),
            trust_proxy=_env_bool("ARTEX_TRUST_PROXY", False),
            trusted_proxy_hops=_env_int("ARTEX_TRUSTED_PROXY_HOPS", 1, minimum=1),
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
            ua_rotation_ban=self.ua_rotation_ban,
            block_hpp=self.block_hpp,
            db_path=self.db_path,
        )


def docs_disabled_from_env() -> bool:
    return _env_bool("ARTEX_DISABLE_DOCS", False)


def _pick_xff_hop(xff: str, trusted_proxy_hops: int) -> str:
    hops = [part.strip() for part in xff.split(",") if part.strip()]
    if not hops:
        return ""
    idx = max(1, int(trusted_proxy_hops))
    return hops[-idx] if len(hops) >= idx else hops[0]


def _extract_client_ip_from_scope(
    scope: dict,
    headers_dict: dict[str, str],
    *,
    trust_proxy: bool = False,
    trusted_proxy_hops: int = 1,
) -> str:
    if trust_proxy:
        chosen = _pick_xff_hop(
            headers_dict.get("x-forwarded-for", ""), trusted_proxy_hops
        )
        if chosen:
            return normalize_ip(chosen)
    client = scope.get("client")
    peer = client[0] if client else ""
    return normalize_ip(peer)


def extract_client_ip(
    request: Request,
    *,
    trust_proxy: bool = False,
    trusted_proxy_hops: int = 1,
) -> str:
    """Resolve canonical client IP without trusting spoofable X-Forwarded-For by default.

    When behind ``trusted_proxy_hops`` trusted reverse proxies (e.g., 1 for Nginx
    ``$proxy_add_x_forwarded_for``, 2 for Cloudflare + Nginx), selects the entry
    appended by the outermost trusted proxy so client-prepended values cannot spoof it.
    """
    if trust_proxy:
        chosen = _pick_xff_hop(
            request.headers.get("x-forwarded-for", ""), trusted_proxy_hops
        )
        if chosen:
            return normalize_ip(chosen)
    peer = request.client.host if request.client else ""
    return normalize_ip(peer)


def _raw_target_from_scope(scope: dict) -> str:
    raw_path_bytes = scope.get("raw_path")
    if isinstance(raw_path_bytes, (bytes, bytearray)) and raw_path_bytes:
        raw_path = raw_path_bytes.decode("latin-1")
    else:
        raw_path = str(scope.get("path", "/"))
    qs_bytes = scope.get("query_string", b"")
    qs = (
        qs_bytes.decode("latin-1")
        if isinstance(qs_bytes, (bytes, bytearray))
        else str(qs_bytes)
    )
    return f"{raw_path}?{qs}" if qs else raw_path


def raw_request_target(request: Request) -> str:
    """Return raw ASGI path + query string before Starlette URL normalization."""
    return _raw_target_from_scope(request.scope)


def _scope_headers(scope: dict) -> tuple[dict[str, str], list[str]]:
    headers: dict[str, str] = {}
    cl_values: list[str] = []
    for raw_k, raw_v in scope.get("headers", ()):
        key = raw_k.decode("latin-1").strip().lower()
        val = raw_v.decode("latin-1")
        if key == "content-length":
            cl_values.append(val)
        if key in headers:
            headers[key] = f"{headers[key]}, {val}"
        else:
            headers[key] = val
    return headers, cl_values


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
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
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


class ArtexGuardMiddleware:
    """Pure ASGI middleware enforcing ``ArtexGuard`` without BaseHTTPMiddleware buffering."""

    def __init__(self, app, *, guard: ArtexGuard, config: ArtexGuardConfig) -> None:
        self.app = app
        self.guard = guard
        self.config = config
        self._warned_untrusted_xff = False

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers_dict, cl_values = _scope_headers(scope)
        if (
            not self.config.trust_proxy
            and headers_dict.get("x-forwarded-for")
            and not self._warned_untrusted_xff
        ):
            self._warned_untrusted_xff = True
            logger.warning(
                "Received X-Forwarded-For while ARTEX_TRUST_PROXY=0; using TCP peer IP. "
                "Set ARTEX_TRUST_PROXY=1 (and ARTEX_TRUSTED_PROXY_HOPS) behind a reverse proxy."
            )

        client_ip = _extract_client_ip_from_scope(
            scope,
            headers_dict,
            trust_proxy=self.config.trust_proxy,
            trusted_proxy_hops=self.config.trusted_proxy_hops,
        )
        raw_target = _raw_target_from_scope(scope)
        path_only = raw_target.split("?", 1)[0]

        if len(cl_values) > 1:
            self.guard.record_probe_hit(client_ip, path_only)
            response = _guard_json_response(400, "request_smuggling", "Bad request")
            await response(scope, receive, send)
            return

        body_limit = (
            self.config.upload_max_body_bytes
            if path_only.startswith("/api/documents")
            else self.config.max_body_bytes
        )
        try:
            validate_content_length(
                cl_values[0] if cl_values else None, max_bytes=body_limit
            )
        except ValueError as exc:
            if "exceeds limit" in str(exc):
                response = _guard_json_response(
                    413, "payload_too_large", "Request body exceeds limit"
                )
            else:
                self.guard.record_probe_hit(client_ip, path_only)
                response = _guard_json_response(
                    400, "invalid_content_length", "Invalid Content-Length"
                )
            await response(scope, receive, send)
            return

        decoded_path = unquote(unquote(path_only))
        if _WEBSHELL_RE.search(raw_target) or _WEBSHELL_RE.search(decoded_path):
            self.guard.block_ip(client_ip, f"Webshell marker probe ({path_only[:48]})")
            response = _guard_json_response(
                403,
                "exploit_marker",
                "Forbidden",
                headers={"Retry-After": str(self.config.ban_retry_after_sec)},
            )
            await response(scope, receive, send)
            return

        decision = self.guard.inspect_request(
            client_ip=client_ip,
            raw_path=raw_target,
            method=scope.get("method", "GET"),
            headers=headers_dict,
        )
        if not decision.allowed:
            response = _guard_json_response(
                decision.status_code,
                decision.code,
                decision.message,
                headers=dict(decision.headers),
            )
            await response(scope, receive, send)
            return

        is_stream = _is_stream_path(path_only)
        if is_stream and not self.guard.acquire_stream_slot(client_ip):
            response = _guard_json_response(
                503,
                "stream_limit_exceeded",
                "Too many concurrent streams",
                headers={"Retry-After": str(self.config.ban_retry_after_sec)},
            )
            await response(scope, receive, send)
            return

        bytes_received = 0

        async def limited_receive():
            nonlocal bytes_received
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                if chunk:
                    bytes_received += len(chunk)
                    if bytes_received > body_limit:
                        raise PayloadTooLargeError
            return message

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                if message["status"] == 404:
                    self.guard.record_probe_hit(client_ip, path_only)
                headers = MutableHeaders(scope=message)
                if "x-powered-by" in headers:
                    del headers["x-powered-by"]
                headers.setdefault("x-content-type-options", "nosniff")
                headers.setdefault("x-frame-options", "DENY")
                headers.setdefault("referrer-policy", "strict-origin-when-cross-origin")
                if requires_no_store(path_only):
                    headers["cache-control"] = "no-store"
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        finally:
            if is_stream:
                self.guard.release_stream_slot(client_ip)


def install_artex_guard(
    app: FastAPI,
    *,
    guard: ArtexGuard | None = None,
    config: ArtexGuardConfig | None = None,
) -> ArtexGuard:
    """Attach ``ArtexGuard`` pure-ASGI middleware and state to a FastAPI app.

    Register this BEFORE the outermost ``request_id`` middleware so ``X-Request-ID``
    is stamped on both normal and guard-blocked responses.
    """
    cfg = config or ArtexGuardConfig.from_env()
    active_guard = guard or cfg.build_guard()
    app.state.artex_guard = active_guard
    app.state.artex_config = cfg
    app.state.idempotency_guard = IdempotencyGuard()

    @app.exception_handler(PayloadTooLargeError)
    async def payload_too_large(_request: Request, _exc: PayloadTooLargeError):
        return _guard_json_response(
            413, "payload_too_large", "Request body exceeds limit"
        )

    app.add_middleware(ArtexGuardMiddleware, guard=active_guard, config=cfg)
    return active_guard
