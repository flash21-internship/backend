import os

import httpx
import psycopg
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

router = APIRouter(tags=["상태 확인"])


class Health(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"status": "ok"}]})

    status: str


class ServiceStatus(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"examples": [{"db": True, "ai": False}]}
    )

    db: bool
    ai: bool


@router.get("/health", summary="API 서버 상태 확인")
def health() -> Health:
    return Health(status="ok")


@router.get("/status", summary="DB와 AI 연결 상태 확인")
def status() -> ServiceStatus:
    return ServiceStatus(db=db_ok(), ai=ai_ok())


def db_ok() -> bool:
    try:
        # 접속 정보는 PGHOST, PGUSER, PGPASSWORD, PGDATABASE 환경 변수에서 읽는다.
        with psycopg.connect(connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False


def ai_ok() -> bool:
    try:
        url = os.getenv("AI_URL", "http://localhost:8001")
        return httpx.get(f"{url}/health", timeout=3).is_success
    except httpx.HTTPError:
        return False
