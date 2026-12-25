"""Standard Webhooks HMAC-SHA256 signature verification matching Leap's server."""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import time
from typing import Any, Mapping, Optional, Sequence, Union

from ._errors import LeapWebhookVerificationError

MAX_TIMESTAMP_DIGITS = 18


def _encode_utf8(value: str, label: str) -> bytes:
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise LeapWebhookVerificationError(f"Invalid UTF-8 in {label}.") from exc


def _get_header(headers: Mapping[str, str], name: str) -> str:
    if not isinstance(headers, Mapping):
        raise LeapWebhookVerificationError("headers must be a mapping of header names to strings.")
    want = name.lower()
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == want:
            if not isinstance(v, str):
                raise LeapWebhookVerificationError(f"Header {name!r} must be a string.")
            return v.strip()
    return ""


def _decode_secret(secret: Any) -> bytes:
    if not isinstance(secret, str):
        raise LeapWebhookVerificationError("Webhook signing secret must be a string.")
    cleaned = secret.strip()
    if not cleaned:
        raise LeapWebhookVerificationError("Webhook signing secret cannot be empty.")
    if cleaned.startswith("whsec_"):
        b64_part = cleaned[len("whsec_") :]
        try:
            decoded = base64.b64decode(b64_part, validate=True)
        except Exception as exc:
            raise LeapWebhookVerificationError("Invalid base64 webhook secret after 'whsec_' prefix.") from exc
        if not decoded:
            raise LeapWebhookVerificationError("Decoded webhook secret is empty.")
        return decoded
    return _encode_utf8(cleaned, "webhook secret")


def verify_webhook_signature(
    payload: Union[bytes, bytearray, memoryview, str],
    headers: Mapping[str, str],
    secrets: Union[str, Sequence[str]],
    *,
    tolerance_seconds: Optional[float] = 300.0,
    now_seconds: Optional[float] = None,
) -> bool:
    """Verify a Leap webhook request following the Standard Webhooks specification.

    Signs the exact raw payload bytes (BOM-safe) as ``f"{msg_id}.{msg_timestamp}." + raw_bytes``.
    Supports rotated secrets (pass a list/tuple of secret strings).
    Pass ``tolerance_seconds=None`` to explicitly disable timestamp checking; ``0`` enforces exact second match.
    """
    if tolerance_seconds is not None:
        if not isinstance(tolerance_seconds, (int, float)) or isinstance(tolerance_seconds, bool):
            raise LeapWebhookVerificationError("tolerance_seconds must be a finite non-negative number or None.")
        if not math.isfinite(tolerance_seconds) or tolerance_seconds < 0:
            raise LeapWebhookVerificationError("tolerance_seconds must be a finite non-negative number or None.")

    if now_seconds is not None:
        if not isinstance(now_seconds, (int, float)) or isinstance(now_seconds, bool):
            raise LeapWebhookVerificationError("now_seconds must be a finite number.")
        if not math.isfinite(now_seconds):
            raise LeapWebhookVerificationError("now_seconds must be a finite number.")

    if isinstance(payload, str):
        raw_bytes = _encode_utf8(payload, "payload")
    elif isinstance(payload, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(payload)
    else:
        raise LeapWebhookVerificationError("payload must be bytes or str.")

    msg_id = _get_header(headers, "webhook-id")
    msg_ts = _get_header(headers, "webhook-timestamp")
    msg_sig = _get_header(headers, "webhook-signature")
    if not msg_id or not msg_ts or not msg_sig:
        raise LeapWebhookVerificationError(
            "Missing required webhook headers (webhook-id, webhook-timestamp, webhook-signature)."
        )

    if not (msg_ts.isascii() and msg_ts.isdigit() and len(msg_ts) <= MAX_TIMESTAMP_DIGITS):
        raise LeapWebhookVerificationError("Invalid webhook-timestamp header.")
    timestamp = int(msg_ts)

    current_time = time.time() if now_seconds is None else float(now_seconds)
    if tolerance_seconds is not None and abs(current_time - timestamp) > tolerance_seconds:
        raise LeapWebhookVerificationError("Webhook timestamp is outside the allowed tolerance window.")

    candidate_sigs: list[bytes] = []
    for part in msg_sig.split():
        if "," not in part:
            continue
        version, sig_value = part.split(",", 1)
        if version == "v1" and sig_value:
            candidate_sigs.append(_encode_utf8(sig_value, "webhook-signature"))
    if not candidate_sigs:
        raise LeapWebhookVerificationError("No v1 signature found in webhook-signature header.")

    if isinstance(secrets, str):
        secret_list: list[Any] = [secrets]
    elif isinstance(secrets, (bytes, bytearray, memoryview)):
        raise LeapWebhookVerificationError("secrets must be a string or sequence of strings, not bytes.")
    elif isinstance(secrets, Sequence):
        secret_list = list(secrets)
    else:
        raise LeapWebhookVerificationError("secrets must be a string or sequence of strings.")

    if not secret_list:
        raise LeapWebhookVerificationError("At least one webhook signing secret is required.")

    signed_content = _encode_utf8(f"{msg_id}.{msg_ts}.", "webhook-id") + raw_bytes

    for secret in secret_list:
        key_bytes = _decode_secret(secret)
        expected = base64.b64encode(hmac.new(key_bytes, signed_content, hashlib.sha256).digest())
        for sig_bytes in candidate_sigs:
            if hmac.compare_digest(expected, sig_bytes):
                return True

    raise LeapWebhookVerificationError("Webhook signature verification failed.")
