"""B HTTP contracts. C's search interface stays independent of history."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.first_search.contracts import Contract, Selection

Version = Annotated[int, Field(strict=True, ge=1)]
NonNegative = Annotated[int, Field(strict=True, ge=0)]


class Initial(Contract):
    type: Literal["initial"]


class Base(Contract):
    type: Literal["base"]
    candidate_version: Version


class ResultScope(Contract):
    type: Literal["result"]
    candidate_version: Version
    result_id: UUID


Scope = Annotated[Initial | Base | ResultScope, Field(discriminator="type")]


class Confirm(Selection):
    scope: Scope = Initial(type="initial")


class Search(Contract):
    criteria_version: Version
    scope: Scope
    limit: int = Field(default=20, strict=True, ge=1, le=100)


class SelectResult(Contract):
    selection_revision: NonNegative
    target: Annotated[Base | ResultScope, Field(discriminator="type")]


class State(Contract):
    candidate_version: Version | None
    root_result_id: UUID | None
    active_result_id: UUID | None
    selection_revision: NonNegative


class Entry(Contract):
    result_id: UUID
    label: str = Field(pattern=r"^R[1-9][0-9]*$")
    source: Literal["mock", "database"]
    criteria_version: Version
    candidate_version: Version
    base_result_id: UUID | None
    scope: Scope
    total: NonNegative
    unverifiable_total: NonNegative = 0


class History(State):
    pending_search: Search | None
    items: list[Entry]
    next_cursor: str | None
