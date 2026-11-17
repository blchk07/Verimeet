from typing import Any


class AppError(Exception):
    """Base domain exception translated into localized HTTP JSON responses."""

    status_code: int = 400

    def __init__(
        self,
        message_key: str,
        *,
        status_code: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.message_key = message_key
        if status_code is not None:
            self.status_code = status_code
        self.params = params or {}
        super().__init__(message_key)


class BadRequestError(AppError):
    status_code = 400


class UnauthorizedError(AppError):
    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class UnprocessableError(AppError):
    status_code = 422
