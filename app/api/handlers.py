"""Translate persistence and first-search failures to the public API contract."""

from fastapi import Request

from app.api.errors import ErrorDetail, error_response
from app.conversations import repository as db
from app.first_search import service as flow
from app.first_search.ai import AIUnavailable
from app.first_search.contracts import SearchRejected, SearchUnavailable
from app.first_search.mocks import UnsupportedExample

ERRORS = {
    UnsupportedExample: (
        422,
        "MOCK_NOT_CONFIGURED",
        "등록된 모의 검색 예시가 없습니다.",
    ),
    flow.InvalidSearchResponse: (
        502,
        "INVALID_SEARCH_RESPONSE",
        "검색 결과 형식을 확인할 수 없습니다.",
    ),
    flow.InvalidAI: (502, "INVALID_AI_RESPONSE", "AI 조건 응답을 확인할 수 없습니다."),
    flow.AITimeout: (504, "AI_TIMEOUT", "조건 추출 시간이 초과되었습니다."),
    AIUnavailable: (503, "AI_UNAVAILABLE", "조건 추출 서버에 연결할 수 없습니다."),
    flow.SearchTimeout: (504, "SEARCH_TIMEOUT", "검색 시간이 초과되었습니다."),
    flow.InvalidEdit: (422, "INVALID_INPUT", "조건 형식과 식별자를 확인해 주세요."),
    flow.StaleVersion: (409, "STALE_VERSION", "현재 조건을 다시 확인해 주세요."),
    flow.Unverifiable: (
        422,
        "UNVERIFIABLE_REQUIRED",
        "확인 불가한 필수 조건을 수정해 주세요.",
    ),
    SearchRejected: (422, "SQL_REJECTED", "검색 조건을 다시 확인해 주세요."),
    SearchUnavailable: (
        503,
        "SEARCH_UNAVAILABLE",
        "지원자 검색 DB에 연결할 수 없습니다.",
    ),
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
            retryable=isinstance(
                exc,
                (
                    db.InProgress,
                    db.StorageUnavailable,
                    flow.AITimeout,
                    AIUnavailable,
                    flow.SearchTimeout,
                    SearchUnavailable,
                ),
            ),
        ),
    )
