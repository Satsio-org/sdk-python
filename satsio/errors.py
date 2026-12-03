"""Errors the client raises."""

from __future__ import annotations

import json
from typing import Any

# Known error_code values.
CODE_API_KEY_INVALID = 3201  # key missing, unknown or deleted
CODE_SIGNATURE_INVALID = 3202
CODE_TIMESTAMP_INVALID = 3203  # X-TIMESTAMP missing or outside the recv window
CODE_IP_NOT_ALLOWED = 3204
CODE_PERMISSION_DENIED = 3205
CODE_DUPLICATE_WITHDRAW_ID = 5006  # client_withdraw_id already used
CODE_WITHDRAW_FEE_CHANGED = 6103  # expected_fee is stale; estimate again
CODE_STREAM_SYMBOL_INVALID = 1505


class SatsioError(Exception):
    """Base class of every error the client raises: network failures, bad
    replies and API errors. Bad arguments raise ValueError instead, before
    anything is sent."""


class NoAPIKeyError(SatsioError):
    """A signed call on a client made without api_key and api_secret."""

    def __init__(self) -> None:
        super().__init__("satsio: this call needs an API key; pass api_key and api_secret to Client")


class APIError(SatsioError):
    """A non-2xx response from the API."""

    def __init__(
        self,
        status_code: int,
        code: int = 0,
        message: str = "",
        request_id: str = "",
        retry_after: float | None = None,
        details: Any = None,
    ) -> None:
        self.status_code = status_code
        self.code = code  # error_code from the body; 0 if the body had none
        self.message = message
        self.request_id = request_id
        self.retry_after = retry_after  # seconds, from the Retry-After header
        # Extra JSON some errors carry, e.g. CODE_WITHDRAW_FEE_CHANGED sends
        # {"expected_fee": ..., "current_fee": ...}.
        self.details = details
        s = f"satsio: http {status_code}"
        if code:
            s += f" code {code}"
        if message:
            s += f": {message}"
        if request_id:
            s += f" (request_id {request_id})"
        super().__init__(s)

    @classmethod
    def from_response(cls, status: int, headers: Any, body: bytes) -> APIError:
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            parsed = {}
        code = parsed.get("error_code") or 0
        # GET /klines errors look like {"s":"error","errmsg":"..."}.
        message = parsed.get("message") or parsed.get("errmsg") or ""
        if not message and not code:
            message = body.decode("utf-8", "replace").strip()  # not our JSON, e.g. a gateway error page
        retry_after = None
        ra = headers.get("Retry-After") if headers is not None else None
        if ra is not None and ra.strip().isdigit():
            retry_after = float(ra)
        return cls(status, int(code), message, parsed.get("request_id") or "", retry_after, parsed.get("details"))


def is_rate_limited(err: BaseException) -> bool:
    """True if err is a 429. Wait err.retry_after seconds before retrying."""
    return isinstance(err, APIError) and err.status_code == 429


def is_duplicate_withdraw(err: BaseException) -> bool:
    """True if a withdrawal was refused because its client_withdraw_id was
    already used, so the first one went through."""
    return isinstance(err, APIError) and err.code == CODE_DUPLICATE_WITHDRAW_ID
