from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.first_search.contracts import Draft, ReferenceDate


class CreateConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(
        default="새 대화", min_length=1, max_length=200, pattern=r"^[^\x00]+$"
    )


class CreateMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=16000, pattern=r"^[^\x00]+$")
    as_of: ReferenceDate | None = None

    @field_validator("content")
    @classmethod
    def nonblank(cls, value: str):
        if not value.strip():
            raise ValueError("Empty message")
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
    assistant_message_id: UUID | None = None
    assistant_content: str | None = None
    intent: Literal["search"] | None = None
    draft: Draft | None = None
    user_message_id: UUID
    content: str
    as_of: date
    created_at: datetime


class Message(BaseModel):
    draft: Draft | None = None
    message_id: UUID
    role: Literal["user", "assistant"]
    content: str
    as_of: date
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    next_cursor: UUID | None
