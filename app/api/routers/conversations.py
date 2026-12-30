from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import conversations as db
from app.api.dependencies import Auth, CurrentSession
from app.api.errors import ErrorDetail, ErrorResponse, error_response
from app.auth_db import PostgresStore


def owner(session: CurrentSession, auth: Auth) -> str:
    # A development-only memory identity must never grant access to persistent data.
    if not isinstance(auth.store, PostgresStore):
        raise db.StorageUnavailable
    return session.user_id


Owner = Annotated[str, Depends(owner)]
Limit = Annotated[int, Query(ge=1, le=100)]


def request_key(
    request: Request,
    key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")],
) -> str:
    if len(request.headers.getlist("Idempotency-Key")) != 1:
        raise HTTPException(
            422,
            ErrorDetail(
                code="INVALID_INPUT", message="요청 키는 한 개만 전달해 주세요."
            ),
        )
    return key


Key = Annotated[str, Depends(request_key)]
CSRF_DOC = {
    "parameters": [
        {
            "name": "X-CSRF-Token",
            "in": "header",
            "required": True,
            "schema": {"type": "string"},
        }
    ]
}

router = APIRouter(
    prefix="/conversations",
    tags=["대화"],
    responses={
        status: {"model": ErrorResponse} for status in (401, 403, 404, 409, 422, 503)
    },
)

ERRORS = {
    db.NotFound: (404, "NOT_FOUND", "요청한 항목을 찾을 수 없습니다."),
    db.InvalidCursor: (422, "INVALID_INPUT", "목록의 커서를 확인해 주세요."),
    db.KeyConflict: (
        409,
        "IDEMPOTENCY_CONFLICT",
        "같은 요청 키에 다른 내용이 전달되었습니다.",
    ),
    db.InProgress: (409, "REQUEST_IN_PROGRESS", "동일한 요청을 처리하고 있습니다."),
    db.StorageUnavailable: (
        503,
        "CONVERSATION_UNAVAILABLE",
        "대화 저장소를 사용할 수 없습니다.",
    ),
}


async def conversation_error(request: Request, exc: Exception):
    status, code, message = ERRORS[type(exc)]
    return error_response(
        request,
        status,
        ErrorDetail(
            code=code,
            message=message,
            retryable=isinstance(exc, (db.InProgress, db.StorageUnavailable)),
        ),
    )


class CreateConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(
        default="새 대화", min_length=1, max_length=200, pattern=r"^[^\x00]+$"
    )


class CreateMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=16000, pattern=r"^[^\x00]+$")
    as_of: date | None = None

    @field_validator("content")
    @classmethod
    def nonblank(cls, value: str):
        if not value.strip():
            raise ValueError("Empty message")
        return value

    @field_validator("as_of", mode="before")
    @classmethod
    def date_format(cls, value):
        if value is not None and (
            not isinstance(value, str)
            or len(value) != 10
            or value[4] != "-"
            or value[7] != "-"
        ):
            raise ValueError("Expected YYYY-MM-DD")
        return value


class Conversation(BaseModel):
    conversation_id: UUID
    title: str
    created_at: datetime
    criteria_version: int | None = None
    candidate_version: int | None = None
    active_result_id: UUID | None = None
    input_locked: bool = False


class MessageCreated(BaseModel):
    user_message_id: UUID
    content: str
    as_of: date
    created_at: datetime


class Message(BaseModel):
    message_id: UUID
    role: Literal["user", "assistant"]
    content: str
    as_of: date
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    next_cursor: UUID | None


@router.post(
    "",
    status_code=201,
    response_model=Conversation,
    summary="대화 생성",
    openapi_extra=CSRF_DOC,
)
def create(body: CreateConversation, user_id: Owner, key: Key):
    return db.create(user_id, body.title, key)


@router.get("", response_model=Page[Conversation], summary="내 대화 목록")
def conversations(user_id: Owner, limit: Limit = 20, cursor: UUID | None = None):
    return db.list_conversations(user_id, cursor, limit)


@router.get("/{cid}", response_model=Conversation, summary="대화 조회")
def detail(cid: UUID, user_id: Owner):
    return db.detail(user_id, cid)


@router.post(
    "/{cid}/messages",
    status_code=201,
    response_model=MessageCreated,
    summary="사용자 메시지 저장",
    openapi_extra=CSRF_DOC,
)
def append(cid: UUID, body: CreateMessage, user_id: Owner, key: Key):
    return db.append_message(user_id, cid, body.content, body.as_of, key)


@router.get("/{cid}/messages", response_model=Page[Message], summary="메시지 이력")
def messages(cid: UUID, user_id: Owner, limit: Limit = 20, cursor: UUID | None = None):
    return db.list_messages(user_id, cid, cursor, limit)
