"""Validated contracts shared by the API and the replaceable M1 services."""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def check_date(value):
    if type(value) is date or (
        isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
    ):
        return value
    raise ValueError("Expected YYYY-MM-DD")


ReferenceDate = Annotated[date, BeforeValidator(check_date)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Label = Annotated[
    str, Field(strict=True, min_length=1, max_length=100, pattern=r"^[^\x00]+$")
]


class Degree(Contract):
    level: Label
    major: Label


class Career(Contract):
    workplace: Label
    min_years: int = Field(strict=True, ge=1, le=100)


Index = Literal["SCIE", "SSCI", "A&HCI", "SCOPUS", "KCI"]
FieldGroup = Literal["인문", "이공"]


class Accepted(Contract):
    """적은 모집 분야에 한해 index 논문을 counts_as 논문으로 인정한다."""

    fields: list[Label] = Field(min_length=1, max_length=50)
    index: Index
    counts_as: Index


class Papers(Contract):
    """빈 목록은 제한 없음을 뜻한다. 주저자는 1저자와 교신저자를 함께 넣는다."""

    min_count: int = Field(strict=True, ge=1, le=1000)
    authors: list[Literal["1저자", "교신저자", "공동저자"]] = Field(default_factory=list, max_length=3)
    indexes: list[Index] = Field(default_factory=list, max_length=5)
    accepted: list[Accepted] = Field(default_factory=list, max_length=10)


class GroupOfField(Contract):
    """모집 분야의 계열. answers에는 계열을 알 수 없는 분야를 사용자에게 되물어 받은 답을 넣는다."""

    group: FieldGroup
    answers: dict[Label, FieldGroup] = Field(default_factory=dict, max_length=50)


class Rule(Contract):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    field: Literal[
        "research_field",
        "top_first_author_count",
        "sci_paper_count",
        "paper_count",
        "field_group",
        "degree",
        "career",
    ]
    operator: Literal["eq", "gte"]
    value: Label | Degree | Career | Papers | GroupOfField | Annotated[int, Field(strict=True, ge=0, le=100000)]
    years: int | None = Field(default=None, strict=True, ge=1, le=100)

    @model_validator(mode="after")
    def valid_rule(self):
        types = {"research_field": str, "field_group": GroupOfField, "degree": Degree, "career": Career}
        if self.field in types:
            valid = (
                self.operator == ("gte" if self.field == "career" else "eq")
                and isinstance(self.value, types[self.field])
                and self.years is None
            )
        elif self.field == "paper_count":
            valid = self.operator == "gte" and isinstance(self.value, Papers)
        else:
            valid = (
                self.operator == "gte"
                and isinstance(self.value, int)
                and (self.years is not None) == (self.field == "top_first_author_count")
            )
        if not valid:
            raise ValueError("Invalid field, operator, value or period")
        return self


class Group(Contract):
    op: Literal["and", "or"]
    items: list[Rule | Group] = Field(min_length=1, max_length=20)

    def can_match(self, unavailable: set[str]) -> bool:
        combine = all if self.op == "and" else any
        return combine(
            item.can_match(unavailable)
            if isinstance(item, Group)
            else item.id not in unavailable
            for item in self.items
        )

    def rules(self, depth=1):
        if depth > 4:
            raise ValueError("Too many nested groups")
        for item in self.items:
            if isinstance(item, Rule):
                yield item
            else:
                yield from item.rules(depth + 1)


class Criteria(Contract):
    as_of: ReferenceDate
    required: Group
    preferred: list[Rule] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_rules(self):
        ids = [r.id for r in (*self.required.rules(), *self.preferred)]
        if len(ids) > 40 or len(ids) != len(set(ids)):
            raise ValueError("Duplicate or excessive criteria")
        return self


ApplicationId = Annotated[
    str, Field(strict=True, min_length=1, max_length=128, pattern=r"^[^\s\x00]+$")
]


class Unknown(Contract):
    criterion_id: str
    reason: str
    application_id: ApplicationId | None = None
    # 값이 있으면 이 모집 분야의 계열을 사용자에게 되묻고, 답을 GroupOfField.answers에 넣어 다시 검색한다.
    ask_group_of: Label | None = None


class Draft(Criteria):
    draft_id: UUID
    revision: int
    unverifiable: list[Unknown]


class Confirmed(Criteria):
    criteria_version: int
    unverifiable: list[Unknown]


class Selection(Contract):
    draft_id: UUID
    revision: int = Field(strict=True, ge=1)


class Edit(Selection):
    as_of: ReferenceDate | None = None
    required: Group | None = None
    preferred: list[Rule] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def nonempty(self):
        fields = self.model_fields_set - {"draft_id", "revision"}
        if not fields or any(getattr(self, f) is None for f in fields):
            raise ValueError("Supply at least one non-null change")
        return self


class Scope(Contract):
    type: Literal["initial"]


class Search(Contract):
    criteria_version: int = Field(strict=True, ge=1)
    scope: Scope
    limit: int = Field(default=20, strict=True, ge=1, le=100)


class Evidence(Contract):
    id: str
    type: Literal["profile", "paper", "degree", "career"]
    title: str
    criterion_id: str


class Row(Contract):
    application_id: ApplicationId
    research_field: str | None = None
    evidence: list[Evidence] = Field(min_length=1)
    matched_preferred: list[str]


class Matches(Contract):
    items: list[Row]
    unverifiable: list[Unknown]

    @model_validator(mode="after")
    def unique_rows(self):
        if len({r.application_id for r in self.items}) != len(self.items):
            raise ValueError("Duplicate application_id")
        return self


class Extractor(Protocol):
    def extract(self, content: str, as_of: date) -> dict | None: ...


class SearchService(Protocol):
    def unavailable(self, criteria: Criteria) -> list[Unknown]: ...
    def search(self, criteria: Criteria) -> Matches: ...


class SearchRejected(Exception):
    pass


class SearchUnavailable(Exception):
    pass
