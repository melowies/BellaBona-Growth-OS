from __future__ import annotations

from typing import Any


class GrowthOSError(Exception):
    code = "growth_os_error"
    http_status = 500

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = details or {}


class ConfigurationError(GrowthOSError):
    code = "configuration_error"


class DuplicateEntityError(GrowthOSError):
    code = "duplicate_entity"
    http_status = 409


class ConflictError(GrowthOSError):
    code = "conflict"
    http_status = 409


class InvalidRequestError(GrowthOSError):
    code = "invalid_request"
    http_status = 422


class UnavailableError(GrowthOSError):
    code = "unavailable"
    http_status = 503


class NotFoundError(GrowthOSError):
    code = "not_found"
    http_status = 404
