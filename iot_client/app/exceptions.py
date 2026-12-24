"""Domain exceptions translated into localized responses."""

from typing import Any


class IoTError(Exception):
    """Base error carrying a localization message key and HTTP status code."""

    def __init__(
        self,
        message_key: str,
        *,
        status_code: int = 400,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.message_key = message_key
        self.status_code = status_code
        self.params = params or {}
        super().__init__(message_key)
