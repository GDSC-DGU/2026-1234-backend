import logging
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppException(Exception):
    """공용 예외. 응답은 `{"error": {"code", "message"}}` 형식이다 (API 명세서 1.5)."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class UnauthorizedException(AppException):
    def __init__(self, message: str = "로그인이 필요합니다.") -> None:
        super().__init__(status.HTTP_401_UNAUTHORIZED, "UNAUTHORIZED", message)


class ForbiddenException(AppException):
    def __init__(self, message: str = "권한이 없습니다.") -> None:
        super().__init__(status.HTTP_403_FORBIDDEN, "FORBIDDEN", message)


class NotFoundException(AppException):
    def __init__(self, code: str = "NOT_FOUND", message: str = "찾을 수 없습니다.") -> None:
        super().__init__(status.HTTP_404_NOT_FOUND, code, message)


class EmailNotAllowedException(AppException):
    def __init__(self, email: str) -> None:
        super().__init__(
            status.HTTP_403_FORBIDDEN,
            "EMAIL_NOT_ALLOWED",
            f"허용되지 않은 이메일 도메인입니다. ({email})",
        )


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"error": {"code": code, "message": message}}
    )


# Pydantic 오류 종류별 안내 문구. {}에는 오류에 담긴 제한값이 들어간다.
# 여기에 없는 종류는 Pydantic의 영어 문구를 그대로 쓴다.
VALIDATION_TEXT = {
    "missing": "꼭 필요한 값입니다",
    "int_type": "정수를 입력해 주세요",
    "int_parsing": "정수를 입력해 주세요",
    "int_from_float": "정수를 입력해 주세요",
    "float_type": "숫자를 입력해 주세요",
    "float_parsing": "숫자를 입력해 주세요",
    "finite_number": "유한한 숫자를 입력해 주세요",
    "string_type": "글자를 입력해 주세요",
    "string_too_short": "{min_length}자 이상 입력해 주세요",
    "string_too_long": "{max_length}자 이하로 입력해 주세요",
    "string_pattern_mismatch": "형식이 올바르지 않습니다",
    "too_long": "{max_length}개 이하여야 합니다",
    "greater_than": "{gt}보다 커야 합니다",
    "greater_than_equal": "{ge} 이상이어야 합니다",
    "less_than": "{lt}보다 작아야 합니다",
    "less_than_equal": "{le} 이하여야 합니다",
    "literal_error": "{expected} 중 하나여야 합니다",
    "enum": "{expected} 중 하나여야 합니다",
}


def _limit_text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # 10.0 → 10
    return str(value).replace(" or ", ", ")  # "'A' or 'B'" → "'A', 'B'"


def validation_message(errors: Sequence[Any]) -> str:
    """검증 오류를 `필드: 이유` 문장으로 바꾼다. 사용자가 보낸 값은 넣지 않는다."""
    parts = []
    for error in errors:
        if error["type"] == "json_invalid":
            return "JSON 형식이 올바르지 않습니다"
        template = VALIDATION_TEXT.get(error["type"])
        if template is None:
            text = str(error["msg"]).removeprefix("Value error, ")
        else:
            limits = {key: _limit_text(value) for key, value in (error.get("ctx") or {}).items()}
            text = template.format(**limits)
        field = ".".join(str(part) for part in error["loc"][1:])  # 맨 앞은 body, query 같은 위치
        parts.append(f"{field}: {text}" if field else text)
    return ", ".join(parts)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppException)
    async def handle_app_exception(_: Request, exc: AppException) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(
            status.HTTP_400_BAD_REQUEST, "VALIDATION_ERROR", validation_message(exc.errors())
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        return error_response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("처리하지 못한 오류", exc_info=exc)
        return error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", "서버 오류가 발생했습니다."
        )
