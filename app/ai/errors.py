"""Typed AI failures. Callers handle AIError; a raw transport or parsing exception never escapes."""

from __future__ import annotations

from app.core.errors import GrowthOSError


class AIError(GrowthOSError):
    code = "ai_error"
    http_status = 503


class AIInterrupted(Exception):
    """The caller asked to stop between two attempts. Not an AIError: nothing failed, and no result may be concluded."""


class AIDisabledError(AIError):
    """The configuration switches AI off."""

    code = "ai_disabled"


class AIUnavailableError(AIError):
    """The runtime is not running, refused the connection or failed internally."""

    code = "ai_unavailable"


class AITimeoutError(AIError):
    code = "ai_timeout"
    http_status = 504


class AIModelMissingError(AIError):
    """The runtime is running but the configured model is not downloaded, or is not a local model."""

    code = "ai_model_missing"


class AIInputTooLongError(AIError):
    """The prompt does not fit the context window. Never truncated silently."""

    code = "ai_input_too_long"
    http_status = 422


class AIInvalidOutputError(AIError):
    """The model answered, but no attempt matched the requested schema."""

    code = "ai_invalid_output"
    http_status = 502
