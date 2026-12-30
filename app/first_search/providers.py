"""Select B's search dependencies once, when the application starts."""

import os

from app import search_limits
from app.first_search.ai import RemoteAI
from app.first_search.contracts import Extractor, SearchService
from app.first_search.mocks import MockAI, MockSearch
from app.first_search.service import FirstSearch


def database_search() -> SearchService:
    # C-05 is optional while the default deployment still uses fixtures.
    try:
        from app.search.service import DatabaseSearch
    except ModuleNotFoundError as exc:
        if exc.name != "app.search.service":
            raise
        raise RuntimeError(
            "FIRST_SEARCH_BACKEND=database requires C-05 (app.search.service)"
        ) from exc
    return DatabaseSearch()


def build_first_search(extractor: Extractor | None = None) -> FirstSearch:
    backend = os.getenv("FIRST_SEARCH_BACKEND", "mock")
    if backend == "mock":
        search = MockSearch()
    elif backend == "database":
        search_limits.max_rows()
        search_limits.timeout_ms()
        search = database_search()
    else:
        raise ValueError("FIRST_SEARCH_BACKEND must be mock or database")
    if extractor is None:
        extractors = {"mock": MockAI, "ai": RemoteAI}
        name = os.getenv("FIRST_SEARCH_EXTRACTOR") or "mock"
        if name not in extractors:
            raise ValueError("FIRST_SEARCH_EXTRACTOR must be mock or ai")
        extractor = extractors[name]()
    return FirstSearch(extractor, search)
