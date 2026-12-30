import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import source_db
from app.main import app

client = TestClient(app)


def test_health():
    assert client.get("/api/health").json() == {"status": "ok"}


def test_status_reports_unreachable_services(monkeypatch):
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "1")
    monkeypatch.setenv("AI_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("SOURCE_DB_HOST", "")
    assert client.get("/api/status").json() == {"db": False, "source_db": False, "ai": False}


def test_source_db_does_not_fall_back_to_local_db(monkeypatch):
    for name in ("HOST", "PORT", "NAME", "USER", "PASSWORD"):
        monkeypatch.setenv(f"SOURCE_DB_{name}", "")
    with pytest.raises(RuntimeError, match="SOURCE_DB_HOST"):
        source_db.connect()


def test_source_db_is_read_only(monkeypatch):
    # 회사 DB 대신 테스트용 DB에 접속해 쓰기가 막히는지 확인한다.
    for name, default in {"HOST": "localhost", "PORT": "5432", "USER": "app", "PASSWORD": "unused", "NAME": "app"}.items():
        key = "PGDATABASE" if name == "NAME" else f"PG{name}"
        monkeypatch.setenv(f"SOURCE_DB_{name}", os.environ.get(key, default))
    with source_db.connect() as conn, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        conn.execute("CREATE TABLE should_not_exist (id int)")
