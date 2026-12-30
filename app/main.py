import os

import httpx
import psycopg
from fastapi import FastAPI

from app import source_db

app = FastAPI(title="backend", docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/status")
def status():
    return {"db": db_ok(), "source_db": source_db_ok(), "ai": ai_ok()}


def db_ok() -> bool:
    try:
        # 접속 정보는 PGHOST, PGUSER, PGPASSWORD, PGDATABASE 환경 변수에서 읽는다.
        with psycopg.connect(connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False


def source_db_ok() -> bool:
    try:
        with source_db.connect() as conn:
            conn.execute("SELECT 1")
        return True
    except (RuntimeError, psycopg.Error):  # RuntimeError: .env에 접속 정보가 없음
        return False


def ai_ok() -> bool:
    try:
        url = os.getenv("AI_URL", "http://localhost:8001")
        return httpx.get(f"{url}/health", timeout=3).is_success
    except httpx.HTTPError:
        return False
