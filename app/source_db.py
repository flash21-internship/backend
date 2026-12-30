"""회사 원천 DB 접속. 실제 테이블명과 접속 정보는 레포에 두지 않는다."""

import os
from pathlib import Path

import psycopg

from app import search_limits

# 검색 SQL이 사용할 수 있는 이름. 가상 데이터는 db/schema.sql, 원천 DB는 매핑 파일이 제공한다.
TABLES = frozenset(
    {"applicants", "achievements", "degrees", "theses", "careers", "top_venues", "code_labels"}
)


def connect() -> psycopg.Connection:
    """읽기 전용으로 접속한다. 접속 정보는 각자의 .env에만 둔다."""
    timeout = search_limits.timeout_ms()
    return psycopg.connect(
        host=_env("SOURCE_DB_HOST"),
        port=_env("SOURCE_DB_PORT"),
        dbname=_env("SOURCE_DB_NAME"),
        user=_env("SOURCE_DB_USER"),
        password=_env("SOURCE_DB_PASSWORD"),
        connect_timeout=3,
        options=f"-c default_transaction_read_only=on -c statement_timeout={timeout}",
    )


def apply_mapping(sql: str, has_params: bool) -> str:
    """SELECT 앞에 매핑 파일을 WITH 절로 붙여 TABLES의 이름을 원천 테이블에 연결한다.

    SOURCE_DB_MAPPING이 비어 있으면 가상 데이터의 테이블을 그대로 쓴다.
    """
    path = os.getenv("SOURCE_DB_MAPPING")
    if not path:
        return sql
    mapping = Path(path).read_text(encoding="utf-8").strip()
    if has_params:  # psycopg는 매개변수가 있을 때만 %를 해석한다.
        mapping = mapping.replace("%", "%%")
    return f"WITH {mapping}\n{sql}"


def _env(name: str) -> str:
    # 빈 값을 그대로 넘기면 PGHOST 등으로 대체되어 로컬 DB에 접속하므로 막는다.
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} 환경 변수를 설정하세요")
    return value
