from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from app.core.responses import ApiResponse


class BusinessError(Exception):
    """可公开的业务错误，只允许传入面向调用方的安全文案。"""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        status_code: int = 400,
        data: dict[str, str | int] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.data = data


def error_response(
    request: Request,
    *,
    status_code: int,
    code: int,
    message: str,
    headers: dict[str, str] | None = None,
    data: dict[str, str | int] | None = None,
) -> JSONResponse:
    """把错误转换为统一信封，保留必要的 HTTP 响应头。"""
    envelope = ApiResponse[dict[str, str | int] | None](
        code=code, message=message, data=data, request_id=request.state.request_id
    )
    return JSONResponse(envelope.model_dump(), status_code=status_code, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    """注册可预期异常的处理器，由 HTTP 中间件兜底未知异常。"""

    @app.exception_handler(BusinessError)
    async def on_business_error(request: Request, exc: BusinessError) -> JSONResponse:
        return error_response(
            request, status_code=exc.status_code, code=exc.code, message=exc.message, data=exc.data
        )

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, _exc: RequestValidationError) -> JSONResponse:
        # 校验错误可能携带原始输入，因此只对外返回固定文案。
        return error_response(request, status_code=422, code=40001, message="Invalid request")

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        try:
            reason = HTTPStatus(exc.status_code).phrase
        except ValueError:
            reason = "HTTP error"
        return error_response(
            request,
            status_code=exc.status_code,
            code=exc.status_code * 100,
            message=reason,
            headers=exc.headers,
        )
