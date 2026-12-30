import pytest

from app import search_limits
from app.first_search.contracts import SearchUnavailable
from app.main import create_app
from app.search import runner


@pytest.mark.parametrize("name", ["SEARCH_MAX_ROWS", "SEARCH_TIMEOUT_MS"])
@pytest.mark.parametrize("invalid", ["no-number", "0", "-1", str(2**63)])
def test_invalid_limit_fails_before_search(monkeypatch, name, invalid):
    monkeypatch.setenv(name, invalid)
    monkeypatch.setenv("FIRST_SEARCH_BACKEND", "database")
    with pytest.raises(RuntimeError, match=name):
        create_app()
    # Even a late configuration error must go through the 503 handler.
    with pytest.raises(SearchUnavailable):
        runner.fetch("SELECT apply_no FROM applicants")


def test_search_limit_boundaries(monkeypatch):
    assert search_limits.timeout_ms() == search_limits.max_rows() == 5000
    monkeypatch.setenv("SEARCH_TIMEOUT_MS", "1")
    monkeypatch.setenv("SEARCH_MAX_ROWS", "1")
    assert search_limits.timeout_ms() == search_limits.max_rows() == 1
    monkeypatch.setenv("SEARCH_TIMEOUT_MS", str(2**31))
    with pytest.raises(RuntimeError, match="SEARCH_TIMEOUT_MS"):
        search_limits.timeout_ms()
