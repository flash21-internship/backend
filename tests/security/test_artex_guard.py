"""Unit tests for ``app.security.artex_guard``."""

import pytest

from app.security.artex_guard import (
    ArtexGuard,
    IdempotencyGuard,
    bound_search_terms,
    build_fts5_match,
    clamp_int,
    escape_like,
    has_artex_marker,
    has_hpp_duplicate_keys,
    has_query_traversal_probe,
    has_request_smuggling_headers,
    has_traversal_probe,
    is_artex_user_agent,
    is_loopback,
    normalize_ip,
    requires_no_store,
    validate_content_length,
    validate_content_type,
    validate_host_header,
)


def test_normalize_ip_and_loopback():
    assert normalize_ip("::ffff:127.0.0.1") == "127.0.0.1"
    assert normalize_ip("::ffff:203.0.113.10") == "203.0.113.10"
    assert is_loopback("::ffff:127.0.0.1")
    assert is_loopback("::1")
    assert not is_loopback("203.0.113.10")


def test_traversal_and_marker_detection():
    for path in (
        "/..%252fetc/passwd",
        "/%2e%2e/secret",
        "/a\\b",
        "/null%00byte",
    ):
        assert has_traversal_probe(path)
    assert not has_traversal_probe("/api/conversations/123")

    assert has_artex_marker("/api/test?x=artex_test_1")
    assert has_artex_marker("/nemesiis-loader")
    assert not has_artex_marker("/api/health")

    # Query traversal check blocks real traversal while allowing benign encoded slashes/dots
    assert has_query_traversal_probe("p=..%252fetc/passwd")
    assert has_query_traversal_probe("p=../../etc/passwd")
    assert not has_query_traversal_probe("q=AI%2FML")
    assert not has_query_traversal_probe("q=a..b")
    assert not has_query_traversal_probe("q=C%2FC%2B%2B")


def test_percent_encoded_decoy_paths_detected():
    guard = ArtexGuard()
    for encoded in ("/.%65nv", "/%77p-login.php", "/.%2565nv", "//wp-admin"):
        assert guard.is_decoy_path(encoded)
    assert not guard.is_decoy_path("/api/health")


def test_content_length_and_content_type_validation():
    assert validate_content_length(None) == 0
    assert validate_content_length("1024", max_bytes=2048) == 1024
    with pytest.raises(ValueError, match="Negative"):
        validate_content_length("-1")
    with pytest.raises(ValueError, match="Invalid"):
        validate_content_length("0x10")
    with pytest.raises(ValueError, match="Invalid"):
        validate_content_length(True)
    with pytest.raises(ValueError, match="exceeds limit"):
        validate_content_length("99999", max_bytes=65536)

    assert validate_content_type("application/json; charset=utf-8")[0]
    assert validate_content_type("multipart/form-data; boundary=---abc")[0]
    assert not validate_content_type("application/json; charset=ibm037")[0]
    assert not validate_content_type('application/json; charset="utf-8"')[0]
    assert not validate_content_type("application/json; foo=bar")[0]
    assert not validate_content_type("application/json; charset=utf-8; charset=utf-8")[
        0
    ]


def test_smuggling_hpp_and_host_allowlist():
    assert has_request_smuggling_headers(
        {"Content-Length": "10", "Transfer-Encoding": "chunked"}
    )
    assert has_request_smuggling_headers({"Transfer-Encoding": "chunked; ext=1"})
    assert not has_request_smuggling_headers({"Transfer-Encoding": "chunked"})

    assert has_hpp_duplicate_keys("/api/search?limit=1&LIMIT=99")
    assert not has_hpp_duplicate_keys("/api/search?limit=1&offset=0")

    allowed = frozenset({"api.example.com"})
    assert validate_host_header("api.example.com:443", allowed)
    assert not validate_host_header("internal.local", allowed)
    assert not validate_host_header("api.example.com@evil.com", allowed)


def test_leet_folded_user_agent_and_benign_suppression():
    assert is_artex_user_agent("artex/1.0")
    assert is_artex_user_agent("4.R.T.3.X/1.0")
    assert is_artex_user_agent("A-R-T-E-X/2.0")
    assert is_artex_user_agent("Cyb3rStr1k3AI/1.0")
    assert not is_artex_user_agent("ArtexeAtlasBot/1.0")
    assert not is_artex_user_agent("SmartExchange/1.0")
    assert not is_artex_user_agent("ChartExpert/2.0")
    assert not is_artex_user_agent("Mozilla/5.0")


def test_query_and_search_helpers():
    assert clamp_int("-1", 20, 1, 100) == 1
    assert clamp_int("500", 20, 1, 100) == 100
    assert clamp_int("abc", 20, 1, 100) == 20
    assert clamp_int(True, 20, 1, 100) == 20

    terms = bound_search_terms("a, b, c, d, e", max_terms=3, max_term_len=4)
    assert terms == ["a", "b", "c"]
    assert build_fts5_match(['hello "world"', "NEAR"]) == '"hello ""world""" OR "NEAR"'
    assert escape_like(r"100%_test\x") == r"100\%\_test\\x"
    assert requires_no_store("/api/auth/me")
    assert requires_no_store("/api/admin/users")
    assert not requires_no_store("/api/health")


def test_guard_404_burst_ttl_expiry_ua_rotation_sse_self_block_and_sqlite_persistence(
    tmp_path,
):
    now = [100.0]
    wall = [1_700_000_000.0]
    db_file = tmp_path / "artex_ops.db"
    guard = ArtexGuard(
        probe_burst_limit=3,
        ban_retry_after_sec=3600,
        max_distinct_uas_per_ip=4,
        max_sse_per_ip=2,
        max_blocked_ips=5,
        db_path=db_file,
        clock=lambda: now[0],
        wall_clock=lambda: wall[0],
    )

    # Admin self-block is prevented
    assert not guard.block_ip("198.51.100.1", "manual", actor_ip="::ffff:198.51.100.1")

    # 404 sliding-window burst triggers auto-block with real TTL
    assert not guard.record_probe_hit("203.0.113.10", "/a")
    assert not guard.record_probe_hit("203.0.113.10", "/b")
    assert guard.record_probe_hit("203.0.113.10", "/c")
    assert guard.is_blocked("::ffff:203.0.113.10")

    # UA rotation burst throttles with 429 WITHOUT permanently banning IP by default
    for i in range(3):
        dec = guard.inspect_request(
            client_ip="203.0.113.20",
            raw_path="/api/health",
            user_agent=f"Browser-{i}",
        )
        assert dec.allowed
    dec = guard.inspect_request(
        client_ip="203.0.113.20",
        raw_path="/api/health",
        user_agent="Browser-3",
    )
    assert not dec.allowed
    assert dec.status_code == 429
    assert ("Retry-After", "3600") in dec.headers
    assert not guard.is_blocked("203.0.113.20")

    # SSE stream slot cap
    assert guard.acquire_stream_slot("203.0.113.30")
    assert guard.acquire_stream_slot("203.0.113.30")
    assert not guard.acquire_stream_slot("203.0.113.30")
    guard.release_stream_slot("203.0.113.30")
    assert guard.acquire_stream_slot("203.0.113.30")

    # Persistence across restart preserves active bans
    reloaded = ArtexGuard(
        db_path=db_file, clock=lambda: now[0], wall_clock=lambda: wall[0]
    )
    assert reloaded.is_blocked("203.0.113.10")
    assert not reloaded.is_blocked("203.0.113.20")
    assert len(reloaded.audit_snapshot()) >= 1

    # Advancing clock past ban_retry_after_sec expires in-memory and SQLite bans
    now[0] += 3600.0
    wall[0] += 3600.0
    assert not guard.is_blocked("203.0.113.10")
    assert guard.blocked_snapshot() == []

    reloaded_expired = ArtexGuard(
        db_path=db_file, clock=lambda: now[0], wall_clock=lambda: wall[0]
    )
    assert not reloaded_expired.is_blocked("203.0.113.10")


def test_idempotency_guard_ttl_and_retry():
    now = [0.0]
    idem = IdempotencyGuard(ttl_sec=10.0, max_entries=2, clock=lambda: now[0])
    assert idem.try_acquire("u1:k1")
    assert not idem.try_acquire("u1:k1")
    idem.release("u1:k1", complete=False)
    assert idem.try_acquire("u1:k1")
    idem.release("u1:k1", complete=True)
    assert not idem.try_acquire("u1:k1")
    now[0] = 11.0
    assert idem.try_acquire("u1:k1")
