"""Search limits shared by app startup and database calls."""

import os


def _positive(name: str, maximum: int) -> int:
    raw = os.getenv(name) or "5000"
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 1 <= value <= maximum:
        raise RuntimeError(f"{name} must be an integer between 1 and {maximum}")
    return value


def max_rows() -> int:
    # PostgreSQL LIMIT is bigint. The runner fetches one additional row.
    return _positive("SEARCH_MAX_ROWS", 2**63 - 2)


def timeout_ms() -> int:
    # PostgreSQL statement_timeout is a signed int in ms. Zero disables it.
    return _positive("SEARCH_TIMEOUT_MS", 2**31 - 1)
