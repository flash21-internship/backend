import logging
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException

from app.api import errors
from app.api.routers import auth, conversations, health, search
from app.auth.postgres import AuthUnavailable
from app.auth.service import AuthService

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="backend",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        exception_handlers={
            HTTPException: errors.http_error,
            RequestValidationError: errors.invalid_input,
            Exception: errors.internal_error,
        },
    )

    app.state.auth = AuthService.from_env()

    @app.exception_handler(AuthUnavailable)
    async def auth_unavailable(request: Request, exc: AuthUnavailable):
        return errors.error_response(
            request,
            503,
            errors.ErrorDetail(
                code="AUTH_UNAVAILABLE",
                message="인증 저장소를 사용할 수 없습니다.",
                retryable=True,
            ),
        )

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = str(uuid4())
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error(
                "request_id=%s error=%s", request.state.request_id, type(exc).__name__
            )
            raise
        response.headers[errors.REQUEST_ID] = request.state.request_id
        if request.scope["path"].startswith(("/api/auth/", "/api/conversations")):
            response.headers["Cache-Control"] = "no-store"
        return response

    header = {errors.REQUEST_ID: {"schema": {"type": "string", "format": "uuid"}}}
    app.include_router(
        health.router,
        prefix="/api",
        responses={
            200: {"headers": header},
            "default": {
                "model": errors.ErrorResponse,
                "description": "공통 오류",
                "headers": header,
            },
        },
    )
    app.include_router(
        auth.router,
        prefix="/api",
        responses={
            503: {"model": errors.ErrorResponse},
            401: {"model": errors.ErrorResponse},
            403: {"model": errors.ErrorResponse},
            422: {"model": errors.ErrorResponse},
        },
    )
    for error in conversations.ERRORS:
        app.add_exception_handler(error, conversations.conversation_error)
    app.include_router(conversations.router, prefix="/api")
    app.include_router(search.router, prefix="/api")
    return app


app = create_app()
