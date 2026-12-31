from uuid import UUID

from fastapi import APIRouter

from app.api.dependencies.conversations import CSRF_DOC, Key, Limit, Owner, Services
from app.api.errors import ErrorResponse
from app.conversations import repository as db
from app.conversations.schemas import (
    Conversation,
    CreateConversation,
    CreateMessage,
    Message,
    MessageCreated,
    Page,
)

router = APIRouter(
    prefix="/conversations",
    tags=["대화"],
    responses={
        status: {"model": ErrorResponse}
        for status in (401, 403, 404, 409, 422, 502, 503, 504)
    },
)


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
def append(cid: UUID, body: CreateMessage, user_id: Owner, key: Key, service: Services):
    return db.append_message(
        user_id,
        cid,
        body.content,
        body.as_of,
        key,
        extract=service.extract,
        save_reply=service.save_reply,
    )


@router.get("/{cid}/messages", response_model=Page[Message], summary="메시지 이력")
def messages(cid: UUID, user_id: Owner, limit: Limit = 20, cursor: UUID | None = None):
    return db.list_messages(user_id, cid, cursor, limit)
