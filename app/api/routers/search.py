from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.dependencies.conversations import CSRF_DOC, Key, Limit, Owner, Services
from app.api.errors import ErrorResponse
from app.first_search import service as first_search
from app.first_search.contracts import (
    Confirmed,
    Contract,
    Draft,
    Edit,
    Matches,
    Search,
    Selection,
)

router = APIRouter(
    prefix="/conversations/{cid}",
    tags=["조건 및 첫 검색"],
    responses={
        status: {"model": ErrorResponse}
        for status in (401, 403, 404, 409, 422, 503, 504)
    },
)


class Current(Contract):
    draft: Draft | None
    confirmed: Confirmed | None


class Confirmation(Contract):
    criteria_version: int
    candidate_version: int | None
    search_required: bool


class Result(Matches):
    result_id: UUID
    label: str
    source: Literal["mock"]
    criteria_version: int
    candidate_version: int
    base_result_id: UUID | None
    total: int
    next_cursor: str | None


@router.get("/criteria", response_model=Current, summary="조건 초안과 확정본 조회")
def current(cid: UUID, user_id: Owner):
    return first_search.read(user_id, cid)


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
def confirm(cid: UUID, user_id: Owner, key: Key, body: Selection, service: Services):
    return service.execute(user_id, cid, key, "confirm", body)


@router.post(
    "/search",
    status_code=201,
    response_model=Result,
    openapi_extra=CSRF_DOC,
    summary="확정 조건으로 첫 모의 검색",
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
    return first_search.result(user_id, cid, rid, cursor, limit)
