from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.api.dependencies.auth import (
    COOKIE,
    Auth,
    CurrentSession,
    check_origin,
    reject_credentials,
)
from app.api.errors import ErrorDetail, ErrorResponse
from app.auth.limits import LoginLimited
from app.auth.models import SESSION_SECONDS, Session
from app.security.middleware import extract_client_ip

router = APIRouter(prefix="/auth", tags=["인증"])


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=1024)


class Identity(BaseModel):
    user_id: str
    display_name: str
    csrf_token: str


def identity_response(session: Session, response: Response) -> Identity:
    return Identity(
        user_id=session.user_id,
        display_name=session.display_name,
        csrf_token=session.csrf_token,
    )


@router.get("/me", summary="현재 사용자 확인")
def me(session: CurrentSession, response: Response) -> Identity:
    return identity_response(session, response)


@router.post(
    "/login",
    dependencies=[Depends(check_origin)],
    summary="로그인",
    responses={
        429: {
            "model": ErrorResponse,
            "headers": {"Retry-After": {"schema": {"type": "integer"}}},
        }
    },
)
def login(body: Login, request: Request, response: Response, auth: Auth) -> Identity:
    artex_cfg = getattr(request.app.state, "artex_config", None)
    trust_proxy = bool(getattr(artex_cfg, "trust_proxy", False))
    trusted_hops = int(getattr(artex_cfg, "trusted_proxy_hops", 1))
    peer = (
        extract_client_ip(
            request, trust_proxy=trust_proxy, trusted_proxy_hops=trusted_hops
        )
        or "unknown"
    )
    try:
        result = auth.login(
            body.username,
            body.password.get_secret_value(),
            request.cookies.get(COOKIE),
            peer=peer,
        )
    except LoginLimited as exc:
        raise HTTPException(
            429,
            ErrorDetail(
                code="LOGIN_LIMITED",
                message="잠시 후 다시 로그인해 주세요.",
                retryable=True,
            ),
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    if result is None:
        reject_credentials()
    token, session = result
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        path="/api",
        httponly=True,
        secure=auth.origin.startswith("https://"),
        samesite="lax",
    )
    return identity_response(session, response)


@router.post(
    "/logout",
    status_code=204,
    summary="로그아웃",
    openapi_extra={
        "parameters": [
            {
                "name": "X-CSRF-Token",
                "in": "header",
                "required": True,
                "description": "로그인 또는 /auth/me 응답의 csrf_token",
                "schema": {"type": "string"},
            }
        ]
    },
)
def logout(
    request: Request, response: Response, auth: Auth, session: CurrentSession
) -> None:
    auth.revoke(request.cookies[COOKIE])
    response.delete_cookie(
        COOKIE,
        path="/api",
        httponly=True,
        secure=auth.origin.startswith("https://"),
        samesite="lax",
    )
