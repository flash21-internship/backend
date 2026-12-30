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


def test_mapping_exposes_only_our_names(db, monkeypatch, tmp_path):
    db.execute("CREATE TABLE original (no text, secret text, memo text)")
    db.execute("INSERT INTO original VALUES ('B01', '비공개', '100%'), ('B02', '비공개', '50')")
    mapping = tmp_path / "mapping.sql"
    mapping.write_text(
        "applicants AS (SELECT no AS apply_no, memo AS name FROM original WHERE memo LIKE '%\\%')",
        encoding="utf-8",
    )
    monkeypatch.setenv("SOURCE_DB_MAPPING", str(mapping))

    query = source_db.apply_mapping("SELECT * FROM applicants", False)
    assert db.execute(query).fetchall() == [("B01", "100%")]
    query = source_db.apply_mapping("SELECT apply_no FROM applicants WHERE apply_no = %(no)s", True)
    assert db.execute(query, {"no": "B01"}).fetchall() == [("B01",)]


def test_without_mapping_uses_synthetic_tables(db, monkeypatch):
    monkeypatch.setenv("SOURCE_DB_MAPPING", "")
    query = source_db.apply_mapping("SELECT count(*) FROM applicants", False)
    assert db.execute(query).fetchone() == (10,)


def test_synthetic_schema_provides_every_table(db):
    rows = db.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'test_fixtures'")
    assert {row[0] for row in rows} == source_db.TABLES
