"""Typed error classes for the Leap Python SDK."""

from __future__ import annotations

from typing import Any, Optional


class LeapError(Exception):
    """Base error raised for Leap API and transport failures."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        error_type: Optional[str] = None,
        code: Optional[str] = None,
        param: Optional[str] = None,
        request_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        generation_id: Optional[str] = None,
        raw: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.error_type = error_type
        self.code = code
        self.param = param
        self.request_id = request_id
        self.idempotency_key = idempotency_key
        self.generation_id = generation_id
        self.raw = raw


class LeapGenerationError(LeapError):
    """Raised when a generation finishes with status 'failed' or 'canceled' ($0 charged)."""

    def __init__(self, generation: dict[str, Any], *, idempotency_key: Optional[str] = None) -> None:
        err_obj = generation.get("error") if isinstance(generation.get("error"), dict) else {}
        status_label = str(generation.get("status", "failed"))
        detail = str(err_obj.get("message") or f"Generation ended with status '{status_label}'.")
        super().__init__(
            detail,
            status=200,
            error_type="generation_error",
            code=str(err_obj.get("code") or status_label),
            generation_id=str(generation.get("id") or ""),
            idempotency_key=idempotency_key,
            raw=generation,
        )
        self.generation = generation


class LeapTimeoutError(LeapError):
    """Raised when waiting for or creating a generation exceeds its overall timeout."""

    def __init__(
        self,
        generation_id: Optional[str],
        timeout_seconds: float,
        idempotency_key: Optional[str] = None,
    ) -> None:
        subject = f"generation {generation_id}" if generation_id else "generation request"
        super().__init__(
            f"Timed out waiting for {subject} after {timeout_seconds:.2f}s",
            status=0,
            error_type="timeout_error",
            code="timeout",
            generation_id=generation_id,
            idempotency_key=idempotency_key,
        )
        self.timeout_seconds = timeout_seconds


class LeapWebhookVerificationError(LeapError):
    """Raised when a Leap Standard Webhooks signature is missing, stale, or invalid."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=0, error_type="webhook_error", code="invalid_signature")


def parse_leap_error_response(
    status: int,
    payload: Any,
    *,
    request_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    generation_id: Optional[str] = None,
) -> LeapError:
    err_obj = payload.get("error") if isinstance(payload, dict) and isinstance(payload.get("error"), dict) else None
    if err_obj is not None:
        message = str(err_obj.get("message") or f"Leap API returned HTTP {status}.")
        return LeapError(
            message,
            status=status,
            error_type=err_obj.get("type"),
            code=err_obj.get("code"),
            param=err_obj.get("param"),
            request_id=err_obj.get("request_id") or request_id,
            idempotency_key=idempotency_key,
            generation_id=generation_id,
            raw=payload,
        )
    return LeapError(
        f"Leap API returned HTTP {status}.",
        status=status,
        request_id=request_id,
        idempotency_key=idempotency_key,
        generation_id=generation_id,
        raw=payload if isinstance(payload, dict) else None,
    )
