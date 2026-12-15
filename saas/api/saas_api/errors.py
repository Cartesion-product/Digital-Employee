"""Shared JSON error responses and request IDs."""

import logging
from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)
REQUEST_ID = "X-Request-ID"


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers


def error_response(
    request: Request, status: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    request_id = request.state.request_id
    return JSONResponse(
        {"error": {"code": code, "message": message}, "request_id": request_id},
        status_code=status,
        headers={**(headers or {}), REQUEST_ID: request_id},
    )


def register_request_handling(app: FastAPI) -> None:
    @app.middleware("http")
    async def identify_request(request: Request, call_next):
        request.state.request_id = uuid4().hex
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error("request %s failed (%s)", request.state.request_id, type(exc).__name__)
            return error_response(request, 500, "internal_error", "Internal server error")
        response.headers[REQUEST_ID] = request.state.request_id
        return response

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        headers = {"Cache-Control": "no-store", **(exc.headers or {})}
        if exc.status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        return error_response(request, exc.status, exc.code, exc.message, headers)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        status = HTTPStatus._value2member_map_.get(exc.status_code)
        code = status.name.lower() if status else "http_error"
        message = status.phrase if status else "HTTP error"
        return error_response(request, exc.status_code, code, message, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def handle_invalid_request(request: Request, _exc: RequestValidationError) -> JSONResponse:
        return error_response(request, 422, "invalid_request", "Request validation failed")
