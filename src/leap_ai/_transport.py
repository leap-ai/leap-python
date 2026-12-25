"""Shared transport validation, retry, URL, and download helpers."""

from __future__ import annotations

import email.utils
import math
import os
import time
from typing import Any, Mapping, Optional
from urllib.parse import quote, urljoin, urlparse

import httpx

from ._errors import LeapError

DEFAULT_BASE_URL = "https://api.tryleap.ai"
SDK_VERSION = "2.0.0"

FINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALLOWED_DOWNLOAD_REDIRECT_SUFFIXES = (
    ".public.blob.vercel-storage.com",
    ".private.blob.vercel-storage.com",
    ".blob.vercel-storage.com",
    ".r2.cloudflarestorage.com",
    ".tryleap.ai",
)
STRIPPED_UNAUTH_HEADERS = frozenset({"x-api-key", "authorization", "cookie", "proxy-authorization"})

MAX_RETRY_AFTER_SECONDS = 60.0
MIN_POLL_INTERVAL_SECONDS = 0.2
LONG_POLL_BUFFER_SECONDS = 15.0
MIN_UPLOAD_PUT_TIMEOUT_SECONDS = 300.0
MAX_UPLOAD_PUT_TIMEOUT_SECONDS = 3600.0


def resolve_base_url(base_url: Optional[str]) -> str:
    candidate = (base_url or DEFAULT_BASE_URL).strip()
    parsed = urlparse(candidate)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid base_url: {candidate!r}")
    if parsed.username or parsed.password:
        raise ValueError("base_url must not contain embedded credentials.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https":
        return candidate.rstrip("/")
    if parsed.scheme == "http" and host in LOOPBACK_HOSTS:
        return candidate.rstrip("/")
    raise ValueError(
        f"Refusing insecure base_url {candidate!r}. Use https:// (plain http:// is allowed only for localhost/127.0.0.1)."
    )


def resolve_api_key(api_key: Optional[str], *, explicit_none: bool) -> Optional[str]:
    if explicit_none:
        return None
    if api_key is not None:
        cleaned = api_key.strip()
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in cleaned):
            raise ValueError("api_key contains invalid control characters.")
        return cleaned or None
    env_key = os.environ.get("LEAP_API_KEY", "").strip()
    if env_key and any(ord(c) < 0x20 or ord(c) == 0x7F for c in env_key):
        raise ValueError("LEAP_API_KEY contains invalid control characters.")
    return env_key or None


def split_model_id(id_or_creator: str, name: Optional[str] = None) -> tuple[str, str]:
    if name is not None:
        if not id_or_creator or not name:
            raise ValueError("Both creator and name are required.")
        return id_or_creator, name
    slash = id_or_creator.find("/")
    if slash <= 0 or slash == len(id_or_creator) - 1 or id_or_creator.find("/", slash + 1) != -1:
        raise ValueError(
            f"Invalid model ID {id_or_creator!r}. Expected 'creator/name' (for example 'google/nano-banana-3')."
        )
    return id_or_creator[:slash], id_or_creator[slash + 1 :]


def encode_segment(segment: str) -> str:
    return quote(str(segment), safe="")


def clamp_wait_seconds(seconds: float) -> int:
    return max(1, min(60, int(math.floor(seconds))))


def merge_headers(*sources: Optional[Mapping[str, str]]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for source in sources:
        if not source:
            continue
        for k, v in source.items():
            merged[k.lower()] = str(v)
    return merged


def filter_query(params: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    if not params:
        return None
    out: dict[str, str] = {}
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            out[k] = "true" if v else "false"
        else:
            out[k] = str(v)
    return out or None


def parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    if not header_value:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        if math.isfinite(secs) and secs >= 0:
            return min(MAX_RETRY_AFTER_SECONDS, secs)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        delta = dt.timestamp() - time.time()
        return min(MAX_RETRY_AFTER_SECONDS, max(0.0, delta))
    except Exception:
        return None


def compute_backoff_seconds(attempt: int, retry_after: Optional[str]) -> float:
    parsed = parse_retry_after(retry_after)
    if parsed is not None:
        return parsed
    return min(MAX_RETRY_AFTER_SECONDS, 0.5 * (2**attempt))


def scale_upload_put_timeout(num_bytes: int, default_timeout: float) -> float:
    # Assume at least 256 KB/s sustained upload, clamped to [5m, 1h] (upload URL lasts 1 hour).
    estimated = max(default_timeout, MIN_UPLOAD_PUT_TIMEOUT_SECONDS, num_bytes / (256 * 1024))
    return min(MAX_UPLOAD_PUT_TIMEOUT_SECONDS, estimated)


def _url_origin(parsed: Any) -> str:
    return f"{parsed.scheme}://{parsed.netloc}".lower()


def _parse_safe_url(raw_url: str, label: str) -> tuple[Any, str]:
    try:
        parsed = urlparse(raw_url)
        _ = parsed.port
        hx = httpx.URL(raw_url)
        host = (parsed.hostname or "").lower()
    except (ValueError, httpx.InvalidURL, UnicodeError) as exc:
        raise LeapError(f"Invalid {label} URL: {exc}", code="invalid_url") from exc
    if not parsed.scheme or not parsed.netloc or not host or not hx.host:
        raise LeapError(f"Refused malformed {label} URL.", code="invalid_url")
    if "@" in parsed.netloc or parsed.username or parsed.password:
        raise LeapError(f"Refused {label} URL with embedded credentials.", code="invalid_url")
    if "\\" in parsed.netloc or host.startswith(".") or host.endswith(".") or ".." in host:
        raise LeapError(f"Refused malformed {label} URL host.", code="invalid_url")
    return parsed, host


def validate_download_url(raw_url: str, base_url: str) -> str:
    parsed, host = _parse_safe_url(raw_url, "download")
    api_parsed = urlparse(base_url)
    if _url_origin(parsed) == _url_origin(api_parsed):
        return raw_url
    if parsed.scheme == "https" and any(host.endswith(s) for s in ALLOWED_DOWNLOAD_REDIRECT_SUFFIXES):
        return raw_url
    raise LeapError(f"Refused download URL from untrusted origin {parsed.netloc!r}.", code="invalid_url")


def validate_upload_url(raw_url: str, base_url: str) -> str:
    parsed, host = _parse_safe_url(raw_url, "upload")
    api_parsed = urlparse(base_url)
    if _url_origin(parsed) == _url_origin(api_parsed):
        return raw_url
    if parsed.scheme == "https" and host:
        return raw_url
    raise LeapError(f"Refused insecure upload URL {raw_url!r}.", code="invalid_url")


def validate_download_redirect(location: str, current_url: str, base_url: str) -> str:
    resolved = urljoin(current_url, location)
    return validate_download_url(resolved, base_url)
