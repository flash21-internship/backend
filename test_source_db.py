import os

import psycopg
import pytest

from app import source_db


def test_does_not_fall_back_to_local_db(monkeypatch):
    for name in ("HOST", "PORT", "NAME", "USER", "PASSWORD"):
        monkeypatch.setenv(f"SOURCE_DB_{name}", "")
    with pytest.raises(RuntimeError, match="SOURCE_DB_HOST"):
        source_db.connect()


def test_is_read_only(monkeypatch):
    # 회사 DB 대신 테스트용 DB에 접속해 쓰기가 막히는지 확인한다.
    defaults = {"HOST": "localhost", "PORT": "5432", "USER": "app", "PASSWORD": "unused", "NAME": "app"}
    for name, default in defaults.items():
        key = "PGDATABASE" if name == "NAME" else f"PG{name}"
        monkeypatch.setenv(f"SOURCE_DB_{name}", os.environ.get(key, default))
    with source_db.connect() as conn, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        conn.execute("CREATE TABLE should_not_exist (id int)")
