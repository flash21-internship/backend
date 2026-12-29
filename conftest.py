from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv

load_dotenv()

DB_DIR = Path(__file__).parent / "db"


@pytest.fixture
def db():
    """임시 스키마에 가상 데이터를 넣고, 끝나면 롤백해 개발용 DB를 건드리지 않는다."""
    with psycopg.connect(connect_timeout=3) as conn:
        conn.execute("CREATE SCHEMA test_fixtures")
        conn.execute("SET LOCAL search_path TO test_fixtures, public")
        for name in ("schema.sql", "seed.sql"):
            conn.execute((DB_DIR / name).read_text(encoding="utf-8"))
        yield conn
        conn.rollback()
