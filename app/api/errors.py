"""RFC 9457 problem+json responses for every error."""

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.services.fetch import GitHubError
from app.services.llm import InvalidReply, LLMError, UnknownModel


# Build the one error shape every failure uses (problem+json).
def problem(
    status: int,
    detail: str,
    headers: Mapping[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        **extra,
    }
    return JSONResponse(
        body, status_code=status, headers=headers, media_type="application/problem+json"
    )


# Errors raised on purpose by a route, such as a bad period.
async def _http_error(_: Request, error: HTTPException) -> JSONResponse:
    return problem(error.status_code, str(error.detail), headers=error.headers)


# A request that does not match the expected fields or types.
async def _validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
    # Only location and message: echoing the input could echo a secret.
    errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in error.errors()]
    return problem(422, "Request validation failed", errors=errors)


# A model provider failed; the error already carries the status to send.
async def _llm_error(_: Request, error: LLMError) -> JSONResponse:
    headers = {"Retry-After": error.retry_after} if error.retry_after else None
    return problem(error.status, str(error), headers=headers)


# A model that is not on the allowed list.
async def _unknown_model(_: Request, error: UnknownModel) -> JSONResponse:
    return problem(400, str(error))


# The model's answer failed its checks twice.
async def _invalid_reply(_: Request, error: InvalidReply) -> JSONResponse:
    return problem(502, str(error))


# GitHub could not be read.
async def _github_error(_: Request, error: GitHubError) -> JSONResponse:
    return problem(502, str(error))


# Connect each kind of error to its handler.
def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(GitHubError, _github_error)  # type: ignore[arg-type]
    app.add_exception_handler(LLMError, _llm_error)  # type: ignore[arg-type]
    app.add_exception_handler(UnknownModel, _unknown_model)  # type: ignore[arg-type]
    app.add_exception_handler(InvalidReply, _invalid_reply)  # type: ignore[arg-type]
    app.add_exception_handler(HTTPException, _http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error)  # type: ignore[arg-type]
