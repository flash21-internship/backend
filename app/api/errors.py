from http import HTTPStatus

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException
from starlette.responses import Response

REQUEST_ID = "X-Request-ID"


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool = False


class ErrorResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "error": {
                        "code": "NOT_FOUND",
                        "message": "요청한 항목을 찾을 수 없습니다.",
                        "retryable": False,
                    },
                    "request_id": "b6fbef8e-6b82-4325-9634-65cd89ce2b10",
                }
            ]
        }
    )

    error: ErrorDetail
    request_id: str


def error_response(
    request: Request,
    status: int,
    error: ErrorDetail,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorResponse(error=error, request_id=request.state.request_id)
    return JSONResponse(
        body.model_dump(),
        status_code=status,
        headers={**(headers or {}), REQUEST_ID: body.request_id},
    )


def http_error(request: Request, exc: HTTPException) -> Response:
    if exc.status_code < 200 or exc.status_code in (204, 205, 304):
        return Response(status_code=exc.status_code, headers=exc.headers)
    if isinstance(exc.detail, ErrorDetail):
        error = exc.detail
    elif exc.status_code == 404:
        error = ErrorDetail(code="NOT_FOUND", message="요청한 항목을 찾을 수 없습니다.")
    elif exc.status_code == 405:
        error = ErrorDetail(
            code="METHOD_NOT_ALLOWED", message="허용되지 않은 요청 방식입니다."
        )
    else:
        try:
            message = HTTPStatus(exc.status_code).phrase
        except ValueError:
            message = "요청을 처리할 수 없습니다."
        error = ErrorDetail(code=f"HTTP_{exc.status_code}", message=message)
    return error_response(request, exc.status_code, error, exc.headers)


def invalid_input(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(
        request,
        422,
        ErrorDetail(code="INVALID_INPUT", message="입력값을 확인해 주세요."),
    )


def internal_error(request: Request, exc: Exception) -> JSONResponse:
    # 예기치 않은 오류는 요청 ID 미들웨어 바깥에서 처리되므로 응답에도 직접 ID를 설정한다.
    return error_response(
        request,
        500,
        ErrorDetail(code="INTERNAL_ERROR", message="요청 처리 중 오류가 발생했습니다."),
    )
