from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import model_validator

from app.api.dependencies.conversations import CSRF_DOC, Key, Limit, Owner, Services
from app.api.errors import ErrorResponse
from app.first_search import repository, service
from app.first_search.contracts import (
    Confirmed,
    Contract,
    Criteria,
    Draft,
    Edit,
    Matches,
    Selection,
)
from app.first_search.schemas import (
    Confirm,
    Entry,
    History,
    Scope,
    Search,
    SelectResult,
    State,
)

router = APIRouter(
    prefix="/conversations/{cid}",
    tags=["조건 및 검색 이력"],
    responses={
        status: {"model": ErrorResponse}
        for status in (401, 403, 404, 409, 422, 502, 503, 504)
    },
)


class Current(Contract):
    draft: Draft | None
    confirmed: Confirmed | None


class Confirmation(Contract):
    criteria_version: int
    candidate_version: int | None
    search_required: bool
    scope: Scope


class Result(Entry, Matches):
    criteria: Criteria
    next_cursor: str | None

    @model_validator(mode="after")
    def count_unverifiable(self):
        # Recompute on replay too, including snapshots without a stored count.
        self.unverifiable_total = len(
            {u.application_id for u in self.unverifiable if u.application_id}
        )
        return self

    @model_validator(mode="before")
    @classmethod
    def read_legacy_mock(cls, data):
        # Old JSONB pages and idempotency responses used synthetic professor IDs.
        # Keep their identifiers scoped to the old mock, never as live application IDs.
        if not isinstance(data, dict) or data.get("source") != "mock":
            return data
        data = dict(data)
        for section in ("items", "unverifiable"):
            records = []
            for row in data.get(section, []):
                if isinstance(row, dict) and "professor_id" in row:
                    row = dict(row)
                    ref = row.pop("professor_id")
                    row.pop("name", None)
                    if ref is not None:
                        row.setdefault("application_id", f"legacy-mock-{ref}")
                records.append(row)
            data[section] = records
        return data


@router.get("/criteria", response_model=Current, summary="조건 초안과 확정본 조회")
def current(cid: UUID, user_id: Owner):
    return repository.read(user_id, cid)


@router.patch(
    "/criteria", response_model=Draft, openapi_extra=CSRF_DOC, summary="조건 수정"
)
def edit(cid: UUID, user_id: Owner, key: Key, body: Edit, service: Services):
    return service.execute(user_id, cid, key, "edit", body)


@router.post(
    "/criteria/cancel", status_code=204, openapi_extra=CSRF_DOC, summary="초안 폐기"
)
def cancel(cid: UUID, user_id: Owner, key: Key, body: Selection, service: Services):
    service.execute(user_id, cid, key, "cancel", body)


@router.post(
    "/criteria/confirm",
    response_model=Confirmation,
    openapi_extra=CSRF_DOC,
    summary="현재 초안 확정",
)
def confirm(cid: UUID, user_id: Owner, key: Key, body: Confirm, service: Services):
    return service.execute(user_id, cid, key, "confirm", body)


@router.post(
    "/search",
    status_code=201,
    response_model=Result,
    openapi_extra=CSRF_DOC,
    summary="확정 범위에서 검색",
)
def search(cid: UUID, user_id: Owner, key: Key, body: Search, service: Services):
    return service.execute(user_id, cid, key, "search", body)


@router.get("/results/{rid}", response_model=Result, summary="저장한 결과와 근거 조회")
def result(
    cid: UUID,
    rid: UUID,
    user_id: Owner,
    limit: Limit = 20,
    cursor: Annotated[str | None, Query(max_length=80)] = None,
):
    return service.result(user_id, cid, rid, cursor, limit)


@router.get("/results", response_model=History, summary="결과 이력과 활성 탭 조회")
def history(
    cid: UUID,
    user_id: Owner,
    limit: Limit = 20,
    cursor: Annotated[str | None, Query(max_length=80)] = None,
):
    return repository.history(user_id, cid, cursor, limit)


@router.post(
    "/result-selection",
    response_model=State,
    openapi_extra=CSRF_DOC,
    summary="저장된 결과 선택 또는 기본 후보군 복귀",
)
def select_result(
    cid: UUID, user_id: Owner, key: Key, body: SelectResult, service: Services
):
    return service.execute(user_id, cid, key, "select", body)
