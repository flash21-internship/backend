from typing import Annotated

from fastapi import Depends, Header, HTTPException, Query, Request

from app.api.dependencies.auth import Auth, CurrentSession
from app.api.errors import ErrorDetail
from app.auth.postgres import PostgresStore
from app.conversations import repository as db
from app.first_search import service as flow
from app.first_search.mocks import MockAI, MockSearch


def services():
    return flow.FirstSearch(MockAI(), MockSearch())


Services = Annotated[flow.FirstSearch, Depends(services)]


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
