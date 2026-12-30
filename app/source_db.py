import os

import psycopg


def connect() -> psycopg.Connection:
    """회사 원천 DB에 읽기 전용으로 접속한다. 접속 정보는 각자의 .env에만 둔다."""
    return psycopg.connect(
        host=_env("SOURCE_DB_HOST"),
        port=_env("SOURCE_DB_PORT"),
        dbname=_env("SOURCE_DB_NAME"),
        user=_env("SOURCE_DB_USER"),
        password=_env("SOURCE_DB_PASSWORD"),
        connect_timeout=3,
        options="-c default_transaction_read_only=on -c statement_timeout=5000",
    )


def _env(name: str) -> str:
    # 빈 값을 그대로 넘기면 PGHOST 등으로 대체되어 로컬 DB에 접속하므로 막는다.
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"{name} 환경 변수를 설정하세요")
    return value
