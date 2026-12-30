from secrets import compare_digest
from typing import Annotated, Never

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyCookie

from app.api.errors import ErrorDetail
from app.auth import AuthService, Session

COOKIE = "session"
cookie = APIKeyCookie(name=COOKIE, auto_error=False)


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth


Auth = Annotated[AuthService, Depends(auth_service)]


def reject_credentials() -> Never:
    raise HTTPException(
        401, ErrorDetail(code="UNAUTHENTICATED", message="인증에 실패했습니다.")
    )


def check_origin(request: Request, auth: Auth):
    if request.headers.getlist("origin") != [auth.origin]:
        raise HTTPException(
            403, ErrorDetail(code="FORBIDDEN", message="허용되지 않은 요청 출처입니다.")
        )


def current_session(
    request: Request, auth: Auth, token: Annotated[str | None, Depends(cookie)]
) -> Session:
    if not token:
        reject_credentials()
    session = auth.get(token)
    if session is None:
        reject_credentials()
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request, auth)
        values = request.headers.getlist("X-CSRF-Token")
        if (
            len(values) != 1
            or not values[0].isascii()
            or not compare_digest(values[0], session.csrf_token)
        ):
            raise HTTPException(
                403, ErrorDetail(code="FORBIDDEN", message="요청 검증에 실패했습니다.")
            )
    if auth.get(token, refresh=True) is None:
        reject_credentials()
    return session


CurrentSession = Annotated[Session, Depends(current_session)]


def require_owner(
    session: Session, *, owner_id: str | None, conversation_id: str, requested_cid: str
) -> None:
    """Use persisted owner and parent IDs, never client-supplied ownership."""
    if owner_id != session.user_id or conversation_id != requested_cid:
        raise HTTPException(404)
