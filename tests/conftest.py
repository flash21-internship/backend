import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from app.auth.postgres import create_user
from app.db.migrations import migrate


@pytest.fixture
def database(monkeypatch):
    if os.getenv("AUTH_TEST_POSTGRES") != "1":
        pytest.skip("requires AUTH_TEST_POSTGRES=1")
    name = "test_auth_" + uuid4().hex
    identifier = sql.Identifier(name)
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            monkeypatch.setenv("PGDATABASE", name)
            monkeypatch.setenv("AUTH_ORIGIN", "https://test.example")
            monkeypatch.delenv("AUTH_BACKEND", raising=False)
            migrate()
            create_user("alice", "Alice", "test-only")
            migrate()
            with psycopg.connect(autocommit=True) as conn:
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))
