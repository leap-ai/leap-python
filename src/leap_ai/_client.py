"""Synchronous (`Leap`) and asynchronous (`AsyncLeap`) clients for the Leap API."""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
import zlib
from typing import Any, Mapping, Optional, Sequence, Union

import httpx

from ._errors import LeapError, LeapGenerationError, LeapTimeoutError, parse_leap_error_response
from ._transport import (
    DEFAULT_BASE_URL,
    FINAL_STATUSES,
    LONG_POLL_BUFFER_SECONDS,
    MIN_POLL_INTERVAL_SECONDS,
    RETRYABLE_STATUSES,
    SDK_VERSION,
    STRIPPED_UNAUTH_HEADERS,
    clamp_wait_seconds,
    compute_backoff_seconds,
    encode_segment,
    filter_query,
    merge_headers,
    resolve_api_key,
    resolve_base_url,
    scale_upload_put_timeout,
    split_model_id,
    validate_download_redirect,
    validate_download_url,
    validate_upload_url,
)
from ._webhooks import verify_webhook_signature

_UNSET = object()

COVERED_OPERATIONS: tuple[str, ...] = (
    "cancelGeneration",
    "completeUpload",
    "createBatch",
    "createCharacter",
    "createGeneration",
    "createQuote",
    "createUpload",
    "createWebhookEndpoint",
    "deleteCharacter",
    "deleteFile",
    "deleteWebhookEndpoint",
    "keepGenerationOutput",
    "listCharacters",
    "listEventDeliveries",
    "listEvents",
    "listGenerations",
    "listModels",
    "listPublicModels",
    "listWebhookEndpoints",
    "redeliverEvent",
    "retrieveBatch",
    "retrieveCharacter",
    "retrieveCredits",
    "retrieveDefaultWebhookSecret",
    "retrieveEvent",
    "retrieveFile",
    "retrieveGeneration",
    "retrieveModel",
    "retrievePublicModel",
    "retrieveWebhookEndpoint",
    "rotateWebhookSecret",
    "testWebhookEndpoint",
    "updateCharacter",
    "updateWebhookEndpoint",
    "uploadFile",
)


class _DeadlineExceeded(Exception):
    def __init__(self, idempotency_key: Optional[str] = None) -> None:
        super().__init__("Deadline exceeded")
        self.idempotency_key = idempotency_key


def _prepare_request(
    *,
    method: str,
    api_key: Optional[str],
    user_agent: str,
    auth: bool,
    json_body: Any,
    raw_body: Optional[bytes],
    headers: Optional[Mapping[str, str]],
) -> tuple[dict[str, str], Optional[dict[str, Any]], Optional[bytes]]:
    if auth and not api_key:
        raise LeapError(
            "Missing Leap API key. Set LEAP_API_KEY or pass api_key=... to Leap().",
            status=401,
            error_type="authentication_error",
            code="missing_api_key",
        )
    req_headers = merge_headers(
        {"accept": "application/json", "user-agent": user_agent},
        {"x-api-key": api_key} if auth and api_key else None,
        {"content-type": "application/json"} if json_body is not None else None,
        headers,
    )
    return req_headers, json_body, raw_body


def _handle_response_parts(
    status_code: int,
    headers: httpx.Headers,
    content: bytes,
    *,
    idempotency_key: Optional[str] = None,
    generation_id: Optional[str] = None,
) -> Any:
    if 300 <= status_code < 400:
        raise LeapError(
            f"Refused HTTP {status_code} redirect on Leap API request.",
            status=status_code,
            error_type="network_error",
            code="redirect_not_allowed",
            idempotency_key=idempotency_key,
            generation_id=generation_id,
        )

    payload: Any = None
    if content:
        try:
            payload = json.loads(content.decode("utf-8"))
        except Exception:
            payload = None

    if not (200 <= status_code < 300):
        raise parse_leap_error_response(
            status_code,
            payload,
            request_id=headers.get("x-request-id"),
            idempotency_key=idempotency_key,
            generation_id=generation_id,
        )

    return payload


def _handle_response(
    response: httpx.Response,
    *,
    idempotency_key: Optional[str] = None,
    generation_id: Optional[str] = None,
) -> Any:
    return _handle_response_parts(
        response.status_code,
        response.headers,
        response.content,
        idempotency_key=idempotency_key,
        generation_id=generation_id,
    )


def _require_generation_dict(
    payload: Any,
    *,
    idempotency_key: Optional[str] = None,
    generation_id: Optional[str] = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), str) or not payload["id"].strip():
        raise LeapError(
            "Leap API returned a malformed generation response (missing id).",
            status=200,
            error_type="api_error",
            code="invalid_response",
            idempotency_key=idempotency_key,
            generation_id=generation_id,
        )
    return payload


def _check_download_headers(resp: httpx.Response, max_bytes: int) -> None:
    if not resp.is_success:
        raise LeapError(f"Failed to download output: HTTP {resp.status_code}.", status=resp.status_code)
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype:
        raise LeapError("Refused HTML response when downloading media output.", status=resp.status_code)
    declared_len = resp.headers.get("content-length")
    if declared_len is not None:
        try:
            parsed_len = int(declared_len.strip())
        except ValueError:
            parsed_len = -1
        if parsed_len > max_bytes:
            raise LeapError(
                f"Downloaded output exceeds max_bytes ({max_bytes}).",
                status=resp.status_code,
                code="max_bytes_exceeded",
            )


def _read_bounded_sync(resp: httpx.Response, max_bytes: int) -> bytes:
    _check_download_headers(resp, max_bytes)
    if resp.is_stream_consumed:
        data = resp.content
        if len(data) > max_bytes:
            raise LeapError(
                f"Downloaded output exceeds max_bytes ({max_bytes}).",
                status=resp.status_code,
                code="max_bytes_exceeded",
            )
        return data
    encoding = (resp.headers.get("content-encoding") or "").strip().lower()
    out = bytearray()

    if encoding in ("", "identity"):
        for chunk in resp.iter_raw(chunk_size=65536):
            if len(out) + len(chunk) > max_bytes:
                raise LeapError(
                    f"Downloaded output exceeds max_bytes ({max_bytes}).",
                    status=resp.status_code,
                    code="max_bytes_exceeded",
                )
            out.extend(chunk)
        return bytes(out)

    if encoding in ("gzip", "x-gzip", "deflate"):
        wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
        dec = zlib.decompressobj(wbits)
        try:
            for raw_chunk in resp.iter_raw(chunk_size=65536):
                remaining = max_bytes - len(out)
                piece = dec.decompress(raw_chunk, remaining + 1)
                out.extend(piece)
                if len(out) > max_bytes or dec.unconsumed_tail:
                    raise LeapError(
                        f"Downloaded output exceeds max_bytes ({max_bytes}).",
                        status=resp.status_code,
                        code="max_bytes_exceeded",
                    )
            remaining = max_bytes - len(out)
            tail = dec.flush(remaining + 1)
            out.extend(tail)
            if len(out) > max_bytes or dec.unconsumed_tail:
                raise LeapError(
                    f"Downloaded output exceeds max_bytes ({max_bytes}).",
                    status=resp.status_code,
                    code="max_bytes_exceeded",
                )
        except zlib.error as exc:
            raise LeapError(f"Corrupted compressed download stream: {exc}", status=resp.status_code) from exc
        return bytes(out)

    raise LeapError(
        f"Unsupported content-encoding {encoding!r} during output download.",
        status=resp.status_code,
        code="unsupported_content_encoding",
    )


async def _read_bounded_async(resp: httpx.Response, max_bytes: int) -> bytes:
    _check_download_headers(resp, max_bytes)
    if resp.is_stream_consumed:
        data = resp.content
        if len(data) > max_bytes:
            raise LeapError(
                f"Downloaded output exceeds max_bytes ({max_bytes}).",
                status=resp.status_code,
                code="max_bytes_exceeded",
            )
        return data
    encoding = (resp.headers.get("content-encoding") or "").strip().lower()
    out = bytearray()

    if encoding in ("", "identity"):
        async for chunk in resp.aiter_raw(chunk_size=65536):
            if len(out) + len(chunk) > max_bytes:
                raise LeapError(
                    f"Downloaded output exceeds max_bytes ({max_bytes}).",
                    status=resp.status_code,
                    code="max_bytes_exceeded",
                )
            out.extend(chunk)
        return bytes(out)

    if encoding in ("gzip", "x-gzip", "deflate"):
        wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
        dec = zlib.decompressobj(wbits)
        try:
            async for raw_chunk in resp.aiter_raw(chunk_size=65536):
                remaining = max_bytes - len(out)
                piece = dec.decompress(raw_chunk, remaining + 1)
                out.extend(piece)
                if len(out) > max_bytes or dec.unconsumed_tail:
                    raise LeapError(
                        f"Downloaded output exceeds max_bytes ({max_bytes}).",
                        status=resp.status_code,
                        code="max_bytes_exceeded",
                    )
            remaining = max_bytes - len(out)
            tail = dec.flush(remaining + 1)
            out.extend(tail)
            if len(out) > max_bytes or dec.unconsumed_tail:
                raise LeapError(
                    f"Downloaded output exceeds max_bytes ({max_bytes}).",
                    status=resp.status_code,
                    code="max_bytes_exceeded",
                )
        except zlib.error as exc:
            raise LeapError(f"Corrupted compressed download stream: {exc}", status=resp.status_code) from exc
        return bytes(out)

    raise LeapError(
        f"Unsupported content-encoding {encoding!r} during output download.",
        status=resp.status_code,
        code="unsupported_content_encoding",
    )


# ---------------------------------------------------------------------------
# Sync Resource Namespaces
# ---------------------------------------------------------------------------


class _SyncPublicModels:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def list(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", "/v1/public/models", auth=False, timeout=timeout)

    def retrieve(
        self, id_or_creator: str, name: Optional[str] = None, *, timeout: Optional[float] = None
    ) -> dict[str, Any]:
        creator, model_name = split_model_id(id_or_creator, name)
        return self._c._request(
            "GET",
            f"/v1/public/models/{encode_segment(creator)}/{encode_segment(model_name)}",
            auth=False,
            timeout=timeout,
        )


class _SyncModels:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def list(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", "/v1/models", auth=True, timeout=timeout)

    def retrieve(
        self, id_or_creator: str, name: Optional[str] = None, *, timeout: Optional[float] = None
    ) -> dict[str, Any]:
        creator, model_name = split_model_id(id_or_creator, name)
        return self._c._request(
            "GET",
            f"/v1/models/{encode_segment(creator)}/{encode_segment(model_name)}",
            auth=True,
            timeout=timeout,
        )


class _SyncQuotes:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def create(
        self,
        *,
        model: str,
        input: dict[str, Any],
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request("POST", "/v1/quotes", auth=True, json_body={"model": model, "input": input}, timeout=timeout)


class _SyncGenerations:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def create(
        self,
        *,
        model: str,
        input: dict[str, Any],
        webhook: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        req_headers = merge_headers(headers, {"idempotency-key": key})
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        body: dict[str, Any] = {"model": model, "input": input}
        if webhook is not None:
            body["webhook"] = webhook
        return self._c._request(
            "POST",
            "/v1/generations",
            auth=True,
            json_body=body,
            headers=req_headers,
            idempotent=True,
            idempotency_key=key,
            timeout=effective_timeout,
        )

    def retrieve(
        self,
        generation_id: str,
        *,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        req_headers = merge_headers(headers)
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        return self._c._request(
            "GET",
            f"/v1/generations/{encode_segment(generation_id)}",
            auth=True,
            headers=req_headers,
            timeout=effective_timeout,
            generation_id=generation_id,
        )

    def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        model: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request(
            "GET",
            "/v1/generations",
            auth=True,
            query={"cursor": cursor, "limit": limit, "model": model, "source": source, "status": status},
            timeout=timeout,
        )

    def cancel(self, generation_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request(
            "POST",
            f"/v1/generations/{encode_segment(generation_id)}/cancel",
            auth=True,
            timeout=timeout,
            generation_id=generation_id,
        )

    def keep_output(self, generation_id: str, index: int = 0, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request(
            "POST",
            f"/v1/generations/{encode_segment(generation_id)}/outputs/{encode_segment(str(index))}/file",
            auth=True,
            timeout=timeout,
            generation_id=generation_id,
        )

    def wait(
        self,
        generation_id: str,
        *,
        poll_wait_seconds: int = 60,
        timeout: float = 600.0,
        throw_on_failure: bool = True,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        return self._wait_until_deadline(
            generation_id,
            deadline=deadline,
            total_timeout=timeout,
            poll_wait_seconds=poll_wait_seconds,
            throw_on_failure=throw_on_failure,
        )

    def _wait_until_deadline(
        self,
        generation_id: str,
        *,
        deadline: float,
        total_timeout: float,
        poll_wait_seconds: int = 60,
        throw_on_failure: bool = True,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LeapTimeoutError(generation_id, total_timeout, idempotency_key=idempotency_key)
            wait_sec = clamp_wait_seconds(min(poll_wait_seconds, max(1.0, remaining)))
            started = time.monotonic()
            try:
                gen = self._c._request(
                    "GET",
                    f"/v1/generations/{encode_segment(generation_id)}",
                    auth=True,
                    headers={"prefer": f"wait={wait_sec}"},
                    timeout=min(remaining, wait_sec + LONG_POLL_BUFFER_SECONDS),
                    deadline=deadline,
                    generation_id=generation_id,
                    idempotency_key=idempotency_key,
                )
            except _DeadlineExceeded:
                raise LeapTimeoutError(generation_id, total_timeout, idempotency_key=idempotency_key) from None

            gen = _require_generation_dict(
                gen,
                idempotency_key=idempotency_key,
                generation_id=generation_id,
            )
            status = gen.get("status")
            if status in FINAL_STATUSES:
                if throw_on_failure and status != "succeeded":
                    raise LeapGenerationError(gen, idempotency_key=idempotency_key)
                return gen

            elapsed = time.monotonic() - started
            if elapsed < MIN_POLL_INTERVAL_SECONDS:
                pause = min(MIN_POLL_INTERVAL_SECONDS - elapsed, max(0.0, deadline - time.monotonic()))
                if pause > 0:
                    time.sleep(pause)

    def run(
        self,
        *,
        model: str,
        input: dict[str, Any],
        webhook: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        wait_seconds: int = 60,
        poll_wait_seconds: int = 60,
        timeout: float = 600.0,
        throw_on_failure: bool = True,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout):
            raise ValueError("timeout must be a finite number of seconds.")
        if timeout <= 0:
            raise LeapTimeoutError(None, timeout, idempotency_key=key)

        deadline = time.monotonic() + timeout
        req_headers = merge_headers(headers, {"idempotency-key": key})
        if timeout >= 2.0:
            create_wait = clamp_wait_seconds(min(wait_seconds, max(1.0, timeout - 1.0)))
            req_headers["prefer"] = f"wait={create_wait}"
            create_timeout = min(timeout, create_wait + LONG_POLL_BUFFER_SECONDS)
        else:
            create_timeout = timeout

        body: dict[str, Any] = {"model": model, "input": input}
        if webhook is not None:
            body["webhook"] = webhook

        try:
            created = self._c._request(
                "POST",
                "/v1/generations",
                auth=True,
                json_body=body,
                headers=req_headers,
                idempotent=True,
                idempotency_key=key,
                timeout=create_timeout,
                deadline=deadline,
            )
        except _DeadlineExceeded:
            raise LeapTimeoutError(None, timeout, idempotency_key=key) from None

        created = _require_generation_dict(created, idempotency_key=key)
        if created.get("status") in FINAL_STATUSES:
            if throw_on_failure and created.get("status") != "succeeded":
                raise LeapGenerationError(created, idempotency_key=key)
            return created

        return self._wait_until_deadline(
            created["id"],
            deadline=deadline,
            total_timeout=timeout,
            poll_wait_seconds=poll_wait_seconds,
            throw_on_failure=throw_on_failure,
            idempotency_key=key,
        )

    def download_output(
        self,
        output_or_url: Union[str, Mapping[str, Any]],
        *,
        timeout: Optional[float] = None,
        max_bytes: int = 500 * 1024 * 1024,
    ) -> bytes:
        raw_url = output_or_url if isinstance(output_or_url, str) else str(output_or_url["url"])
        return self._c._download_unauthenticated(raw_url, timeout=timeout, max_bytes=max_bytes)


class _SyncBatches:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def create(
        self,
        *,
        requests: Sequence[dict[str, Any]],
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        req_headers = merge_headers(headers, {"idempotency-key": key})
        return self._c._request(
            "POST",
            "/v1/batches",
            auth=True,
            json_body={"requests": list(requests)},
            headers=req_headers,
            idempotent=True,
            idempotency_key=key,
            timeout=timeout,
        )

    def retrieve(
        self,
        batch_id: str,
        *,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        req_headers: dict[str, str] = {}
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        return self._c._request(
            "GET",
            f"/v1/batches/{encode_segment(batch_id)}",
            auth=True,
            headers=req_headers,
            timeout=effective_timeout,
        )


class _SyncFiles:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def upload_image(
        self,
        data: bytes,
        *,
        content_type: str,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request(
            "POST",
            "/v1/files",
            auth=True,
            raw_body=bytes(data),
            query={"filename": filename},
            headers={"content-type": content_type},
            timeout=timeout,
        )

    def retrieve(self, file_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", f"/v1/files/{encode_segment(file_id)}", auth=True, timeout=timeout)

    def delete(self, file_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("DELETE", f"/v1/files/{encode_segment(file_id)}", auth=True, timeout=timeout)


class _SyncUploads:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def create(
        self,
        *,
        content_type: str,
        bytes: int,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"content_type": content_type, "bytes": bytes}
        if filename is not None:
            body["filename"] = filename
        return self._c._request("POST", "/v1/uploads", auth=True, json_body=body, timeout=timeout)

    def complete(
        self,
        upload_id: str,
        *,
        body: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request(
            "POST",
            f"/v1/uploads/{encode_segment(upload_id)}/complete",
            auth=True,
            json_body={} if body is None else body,
            timeout=timeout,
        )

    def upload_media(
        self,
        data: bytes,
        *,
        content_type: str,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        payload = bytes(data)
        slot = self.create(content_type=content_type, bytes=len(payload), filename=filename, timeout=timeout)
        upload_url = str(slot["upload_url"])
        upload_headers = {str(k): str(v) for k, v in dict(slot.get("upload_headers") or {}).items()}
        put_timeout = timeout if timeout is not None else scale_upload_put_timeout(len(payload), self._c._default_timeout)
        self._c._put_unauthenticated(upload_url, payload, headers=upload_headers, timeout=put_timeout)
        return self.complete(str(slot["id"]), timeout=timeout)


class _SyncCharacters:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request("GET", "/v1/characters", auth=True, query={"cursor": cursor, "limit": limit}, timeout=timeout)

    def create(self, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("POST", "/v1/characters", auth=True, json_body=body, timeout=timeout)

    def retrieve(self, character_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", f"/v1/characters/{encode_segment(character_id)}", auth=True, timeout=timeout)

    def update(self, character_id: str, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("PATCH", f"/v1/characters/{encode_segment(character_id)}", auth=True, json_body=body, timeout=timeout)

    def delete(self, character_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("DELETE", f"/v1/characters/{encode_segment(character_id)}", auth=True, timeout=timeout)


class _SyncCredits:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def retrieve(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", "/v1/credits", auth=True, timeout=timeout)


class _SyncWebhooks:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request("GET", "/v1/webhook_endpoints", auth=True, query={"cursor": cursor, "limit": limit}, timeout=timeout)

    def create(self, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("POST", "/v1/webhook_endpoints", auth=True, json_body=body, timeout=timeout)

    def retrieve(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, timeout=timeout)

    def update(self, endpoint_id: str, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("PATCH", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, json_body=body, timeout=timeout)

    def delete(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("DELETE", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, timeout=timeout)

    def rotate_secret(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("POST", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}/rotate_secret", auth=True, timeout=timeout)

    def test(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("POST", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}/test", auth=True, timeout=timeout)

    def retrieve_default_secret(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", "/v1/webhooks/default/secret", auth=True, timeout=timeout)

    verify_signature = staticmethod(verify_webhook_signature)


class _SyncEvents:
    def __init__(self, client: Leap) -> None:
        self._c = client

    def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        type: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request(
            "GET", "/v1/events", auth=True, query={"cursor": cursor, "limit": limit, "type": type}, timeout=timeout
        )

    def retrieve(self, event_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return self._c._request("GET", f"/v1/events/{encode_segment(event_id)}", auth=True, timeout=timeout)

    def list_deliveries(
        self,
        event_id: str,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return self._c._request(
            "GET",
            f"/v1/events/{encode_segment(event_id)}/deliveries",
            auth=True,
            query={"cursor": cursor, "limit": limit},
            timeout=timeout,
        )

    def redeliver(
        self,
        event_id: str,
        *,
        endpoint: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if endpoint is not None:
            body["endpoint"] = endpoint
        return self._c._request(
            "POST", f"/v1/events/{encode_segment(event_id)}/redeliver", auth=True, json_body=body, timeout=timeout
        )


class Leap:
    """Synchronous Leap API client."""

    def __init__(
        self,
        api_key: Any = _UNSET,
        *,
        base_url: Optional[str] = None,
        max_retries: int = 2,
        timeout: float = 75.0,
        http_client: Optional[httpx.Client] = None,
        user_agent: Optional[str] = None,
    ) -> None:
        self._api_key = resolve_api_key(
            None if api_key is _UNSET else api_key,
            explicit_none=(api_key is None),
        )
        self._base_url = resolve_base_url(base_url)
        self._max_retries = max(0, int(max_retries))
        self._default_timeout = float(timeout)
        self._user_agent = f"leap-ai-python/{SDK_VERSION}" + (f" {user_agent}" if user_agent else "")
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(follow_redirects=False)

        self.public_models = _SyncPublicModels(self)
        self.models = _SyncModels(self)
        self.quotes = _SyncQuotes(self)
        self.generations = _SyncGenerations(self)
        self.batches = _SyncBatches(self)
        self.files = _SyncFiles(self)
        self.uploads = _SyncUploads(self)
        self.characters = _SyncCharacters(self)
        self.credits = _SyncCredits(self)
        self.webhooks = _SyncWebhooks(self)
        self.events = _SyncEvents(self)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Leap:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool,
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        idempotent: bool = False,
        idempotency_key: Optional[str] = None,
        generation_id: Optional[str] = None,
        timeout: Optional[float] = None,
        deadline: Optional[float] = None,
    ) -> Any:
        req_headers, json_payload, raw_payload = _prepare_request(
            method=method,
            api_key=self._api_key,
            user_agent=self._user_agent,
            auth=auth,
            json_body=json_body,
            raw_body=raw_body,
            headers=headers,
        )
        url = f"{self._base_url}{path}"
        params = filter_query(query)
        can_retry = method == "GET" or (method == "POST" and idempotent)
        attempts = self._max_retries + 1 if can_retry else 1

        for attempt in range(attempts):
            attempt_timeout = self._default_timeout if timeout is None else float(timeout)
            capped_by_deadline = False
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise _DeadlineExceeded(idempotency_key)
                if rem <= attempt_timeout:
                    attempt_timeout = rem
                    capped_by_deadline = True

            try:
                if deadline is not None:
                    with self._client.stream(
                        method,
                        url,
                        params=params,
                        headers=req_headers,
                        json=json_payload,
                        content=raw_payload,
                        timeout=attempt_timeout,
                        follow_redirects=False,
                    ) as response:
                        status_code = response.status_code
                        resp_headers = response.headers
                        if can_retry and status_code in RETRYABLE_STATUSES and attempt + 1 < attempts:
                            body_bytes = b""
                        else:
                            chunks = bytearray()
                            for chunk in response.iter_bytes():
                                chunks.extend(chunk)
                                if time.monotonic() >= deadline:
                                    raise _DeadlineExceeded(idempotency_key)
                            body_bytes = bytes(chunks)
                else:
                    response = self._client.request(
                        method,
                        url,
                        params=params,
                        headers=req_headers,
                        json=json_payload,
                        content=raw_payload,
                        timeout=attempt_timeout,
                        follow_redirects=False,
                    )
                    status_code = response.status_code
                    resp_headers = response.headers
                    body_bytes = response.content
            except _DeadlineExceeded:
                raise
            except httpx.TimeoutException as exc:
                if capped_by_deadline:
                    raise _DeadlineExceeded(idempotency_key) from None
                if attempt + 1 < attempts:
                    delay = compute_backoff_seconds(attempt, None)
                    if deadline is not None:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise _DeadlineExceeded(idempotency_key) from None
                        delay = min(delay, rem)
                    time.sleep(delay)
                    continue
                raise LeapError(
                    f"Request timed out: {exc}",
                    status=0,
                    error_type="network_error",
                    code="timeout",
                    idempotency_key=idempotency_key,
                    generation_id=generation_id,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt + 1 < attempts:
                    delay = compute_backoff_seconds(attempt, None)
                    if deadline is not None:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise _DeadlineExceeded(idempotency_key) from None
                        delay = min(delay, rem)
                    time.sleep(delay)
                    continue
                raise LeapError(
                    f"Network error: {exc}",
                    status=0,
                    error_type="network_error",
                    code="network_error",
                    idempotency_key=idempotency_key,
                    generation_id=generation_id,
                ) from exc

            if can_retry and status_code in RETRYABLE_STATUSES and attempt + 1 < attempts:
                delay = compute_backoff_seconds(attempt, resp_headers.get("retry-after"))
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise _DeadlineExceeded(idempotency_key)
                    if delay >= rem:
                        time.sleep(rem)
                        raise _DeadlineExceeded(idempotency_key)
                time.sleep(delay)
                continue

            return _handle_response_parts(
                status_code,
                resp_headers,
                body_bytes,
                idempotency_key=idempotency_key,
                generation_id=generation_id,
            )

        raise LeapError("Request failed after retries.", status=0, error_type="network_error", idempotency_key=idempotency_key)

    def _put_unauthenticated(
        self, url: str, data: bytes, *, headers: Mapping[str, str], timeout: float
    ) -> None:
        valid_url = validate_upload_url(url, self._base_url)
        # Standalone Request + auth=None guarantees caller http_client default headers/auth never leak to storage
        clean_headers = {k: v for k, v in headers.items() if k.lower() not in STRIPPED_UNAUTH_HEADERS}
        req = httpx.Request(
            "PUT",
            valid_url,
            content=data,
            headers=clean_headers,
            extensions={"timeout": httpx.Timeout(timeout).as_dict()},
        )
        try:
            resp = self._client.send(req, auth=None, follow_redirects=False)
        except httpx.TimeoutException as exc:
            raise LeapError(f"Upload timed out: {exc}", status=0, error_type="network_error", code="timeout") from exc
        except httpx.HTTPError as exc:
            raise LeapError(f"Upload failed: {exc}", status=0, error_type="network_error", code="network_error") from exc
        if not resp.is_success:
            raise LeapError(f"Signed upload PUT returned HTTP {resp.status_code}.", status=resp.status_code)

    def _download_unauthenticated(self, raw_url: str, *, timeout: Optional[float], max_bytes: int) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative.")
        first_url = validate_download_url(raw_url, self._base_url)
        eff_timeout = self._default_timeout if timeout is None else float(timeout)
        req_headers = {"user-agent": self._user_agent, "accept-encoding": "identity"}
        ext = {"timeout": httpx.Timeout(eff_timeout).as_dict()}
        resp: Optional[httpx.Response] = None
        try:
            resp = self._client.send(
                httpx.Request("GET", first_url, headers=req_headers, extensions=ext),
                auth=None,
                follow_redirects=False,
                stream=True,
            )
            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location")
                status_code = resp.status_code
                resp.close()
                resp = None
                if not loc:
                    raise LeapError(f"Download redirect HTTP {status_code} missing Location.", status=status_code)
                next_url = validate_download_redirect(loc, first_url, self._base_url)
                resp = self._client.send(
                    httpx.Request("GET", next_url, headers=req_headers, extensions=ext),
                    auth=None,
                    follow_redirects=False,
                    stream=True,
                )
                if 300 <= resp.status_code < 400:
                    raise LeapError(
                        "Refused second redirect during output download.",
                        status=resp.status_code,
                        code="redirect_not_allowed",
                    )
            return _read_bounded_sync(resp, max_bytes)
        except httpx.TimeoutException as exc:
            raise LeapError(f"Download timed out: {exc}", status=0, error_type="network_error", code="timeout") from exc
        except httpx.HTTPError as exc:
            raise LeapError(f"Download failed: {exc}", status=0, error_type="network_error", code="network_error") from exc
        finally:
            if resp is not None:
                resp.close()


# ---------------------------------------------------------------------------
# Async Resource Namespaces
# ---------------------------------------------------------------------------


class _AsyncPublicModels:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def list(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/public/models", auth=False, timeout=timeout)

    async def retrieve(
        self, id_or_creator: str, name: Optional[str] = None, *, timeout: Optional[float] = None
    ) -> dict[str, Any]:
        creator, model_name = split_model_id(id_or_creator, name)
        return await self._c._request(
            "GET",
            f"/v1/public/models/{encode_segment(creator)}/{encode_segment(model_name)}",
            auth=False,
            timeout=timeout,
        )


class _AsyncModels:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def list(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/models", auth=True, timeout=timeout)

    async def retrieve(
        self, id_or_creator: str, name: Optional[str] = None, *, timeout: Optional[float] = None
    ) -> dict[str, Any]:
        creator, model_name = split_model_id(id_or_creator, name)
        return await self._c._request(
            "GET",
            f"/v1/models/{encode_segment(creator)}/{encode_segment(model_name)}",
            auth=True,
            timeout=timeout,
        )


class _AsyncQuotes:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def create(
        self, *, model: str, input: dict[str, Any], timeout: Optional[float] = None
    ) -> dict[str, Any]:
        return await self._c._request("POST", "/v1/quotes", auth=True, json_body={"model": model, "input": input}, timeout=timeout)


class _AsyncGenerations:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def create(
        self,
        *,
        model: str,
        input: dict[str, Any],
        webhook: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        req_headers = merge_headers(headers, {"idempotency-key": key})
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        body: dict[str, Any] = {"model": model, "input": input}
        if webhook is not None:
            body["webhook"] = webhook
        return await self._c._request(
            "POST",
            "/v1/generations",
            auth=True,
            json_body=body,
            headers=req_headers,
            idempotent=True,
            idempotency_key=key,
            timeout=effective_timeout,
        )

    async def retrieve(
        self,
        generation_id: str,
        *,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        req_headers = merge_headers(headers)
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        return await self._c._request(
            "GET",
            f"/v1/generations/{encode_segment(generation_id)}",
            auth=True,
            headers=req_headers,
            timeout=effective_timeout,
            generation_id=generation_id,
        )

    async def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        model: Optional[str] = None,
        source: Optional[str] = None,
        status: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request(
            "GET",
            "/v1/generations",
            auth=True,
            query={"cursor": cursor, "limit": limit, "model": model, "source": source, "status": status},
            timeout=timeout,
        )

    async def cancel(self, generation_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request(
            "POST",
            f"/v1/generations/{encode_segment(generation_id)}/cancel",
            auth=True,
            timeout=timeout,
            generation_id=generation_id,
        )

    async def keep_output(self, generation_id: str, index: int = 0, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request(
            "POST",
            f"/v1/generations/{encode_segment(generation_id)}/outputs/{encode_segment(str(index))}/file",
            auth=True,
            timeout=timeout,
            generation_id=generation_id,
        )

    async def wait(
        self,
        generation_id: str,
        *,
        poll_wait_seconds: int = 60,
        timeout: float = 600.0,
        throw_on_failure: bool = True,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        return await self._wait_until_deadline(
            generation_id,
            deadline=deadline,
            total_timeout=timeout,
            poll_wait_seconds=poll_wait_seconds,
            throw_on_failure=throw_on_failure,
        )

    async def _wait_until_deadline(
        self,
        generation_id: str,
        *,
        deadline: float,
        total_timeout: float,
        poll_wait_seconds: int = 60,
        throw_on_failure: bool = True,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LeapTimeoutError(generation_id, total_timeout, idempotency_key=idempotency_key)
            wait_sec = clamp_wait_seconds(min(poll_wait_seconds, max(1.0, remaining)))
            started = time.monotonic()
            try:
                gen = await self._c._request(
                    "GET",
                    f"/v1/generations/{encode_segment(generation_id)}",
                    auth=True,
                    headers={"prefer": f"wait={wait_sec}"},
                    timeout=min(remaining, wait_sec + LONG_POLL_BUFFER_SECONDS),
                    deadline=deadline,
                    generation_id=generation_id,
                    idempotency_key=idempotency_key,
                )
            except _DeadlineExceeded:
                raise LeapTimeoutError(generation_id, total_timeout, idempotency_key=idempotency_key) from None

            gen = _require_generation_dict(
                gen,
                idempotency_key=idempotency_key,
                generation_id=generation_id,
            )
            status = gen.get("status")
            if status in FINAL_STATUSES:
                if throw_on_failure and status != "succeeded":
                    raise LeapGenerationError(gen, idempotency_key=idempotency_key)
                return gen

            elapsed = time.monotonic() - started
            if elapsed < MIN_POLL_INTERVAL_SECONDS:
                pause = min(MIN_POLL_INTERVAL_SECONDS - elapsed, max(0.0, deadline - time.monotonic()))
                if pause > 0:
                    await asyncio.sleep(pause)

    async def run(
        self,
        *,
        model: str,
        input: dict[str, Any],
        webhook: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        wait_seconds: int = 60,
        poll_wait_seconds: int = 60,
        timeout: float = 600.0,
        throw_on_failure: bool = True,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout):
            raise ValueError("timeout must be a finite number of seconds.")
        if timeout <= 0:
            raise LeapTimeoutError(None, timeout, idempotency_key=key)

        deadline = time.monotonic() + timeout
        req_headers = merge_headers(headers, {"idempotency-key": key})
        if timeout >= 2.0:
            create_wait = clamp_wait_seconds(min(wait_seconds, max(1.0, timeout - 1.0)))
            req_headers["prefer"] = f"wait={create_wait}"
            create_timeout = min(timeout, create_wait + LONG_POLL_BUFFER_SECONDS)
        else:
            create_timeout = timeout

        body: dict[str, Any] = {"model": model, "input": input}
        if webhook is not None:
            body["webhook"] = webhook

        try:
            created = await self._c._request(
                "POST",
                "/v1/generations",
                auth=True,
                json_body=body,
                headers=req_headers,
                idempotent=True,
                idempotency_key=key,
                timeout=create_timeout,
                deadline=deadline,
            )
        except _DeadlineExceeded:
            raise LeapTimeoutError(None, timeout, idempotency_key=key) from None

        created = _require_generation_dict(created, idempotency_key=key)
        if created.get("status") in FINAL_STATUSES:
            if throw_on_failure and created.get("status") != "succeeded":
                raise LeapGenerationError(created, idempotency_key=key)
            return created

        return await self._wait_until_deadline(
            created["id"],
            deadline=deadline,
            total_timeout=timeout,
            poll_wait_seconds=poll_wait_seconds,
            throw_on_failure=throw_on_failure,
            idempotency_key=key,
        )

    async def download_output(
        self,
        output_or_url: Union[str, Mapping[str, Any]],
        *,
        timeout: Optional[float] = None,
        max_bytes: int = 500 * 1024 * 1024,
    ) -> bytes:
        raw_url = output_or_url if isinstance(output_or_url, str) else str(output_or_url["url"])
        return await self._c._download_unauthenticated(raw_url, timeout=timeout, max_bytes=max_bytes)


class _AsyncBatches:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def create(
        self,
        *,
        requests: Sequence[dict[str, Any]],
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        merged_caller = merge_headers(headers)
        key = idempotency_key or merged_caller.get("idempotency-key") or str(uuid.uuid4())
        req_headers = merge_headers(headers, {"idempotency-key": key})
        return await self._c._request(
            "POST",
            "/v1/batches",
            auth=True,
            json_body={"requests": list(requests)},
            headers=req_headers,
            idempotent=True,
            idempotency_key=key,
            timeout=timeout,
        )

    async def retrieve(
        self,
        batch_id: str,
        *,
        wait_seconds: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        req_headers: dict[str, str] = {}
        effective_timeout = timeout
        if wait_seconds is not None:
            clamped = clamp_wait_seconds(wait_seconds)
            req_headers["prefer"] = f"wait={clamped}"
            if effective_timeout is None:
                effective_timeout = max(self._c._default_timeout, clamped + LONG_POLL_BUFFER_SECONDS)
        return await self._c._request(
            "GET",
            f"/v1/batches/{encode_segment(batch_id)}",
            auth=True,
            headers=req_headers,
            timeout=effective_timeout,
        )


class _AsyncFiles:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def upload_image(
        self,
        data: bytes,
        *,
        content_type: str,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request(
            "POST",
            "/v1/files",
            auth=True,
            raw_body=bytes(data),
            query={"filename": filename},
            headers={"content-type": content_type},
            timeout=timeout,
        )

    async def retrieve(self, file_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", f"/v1/files/{encode_segment(file_id)}", auth=True, timeout=timeout)

    async def delete(self, file_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("DELETE", f"/v1/files/{encode_segment(file_id)}", auth=True, timeout=timeout)


class _AsyncUploads:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def create(
        self,
        *,
        content_type: str,
        bytes: int,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"content_type": content_type, "bytes": bytes}
        if filename is not None:
            body["filename"] = filename
        return await self._c._request("POST", "/v1/uploads", auth=True, json_body=body, timeout=timeout)

    async def complete(
        self,
        upload_id: str,
        *,
        body: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request(
            "POST",
            f"/v1/uploads/{encode_segment(upload_id)}/complete",
            auth=True,
            json_body={} if body is None else body,
            timeout=timeout,
        )

    async def upload_media(
        self,
        data: bytes,
        *,
        content_type: str,
        filename: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        payload = bytes(data)
        slot = await self.create(content_type=content_type, bytes=len(payload), filename=filename, timeout=timeout)
        upload_url = str(slot["upload_url"])
        upload_headers = {str(k): str(v) for k, v in dict(slot.get("upload_headers") or {}).items()}
        put_timeout = timeout if timeout is not None else scale_upload_put_timeout(len(payload), self._c._default_timeout)
        await self._c._put_unauthenticated(upload_url, payload, headers=upload_headers, timeout=put_timeout)
        return await self.complete(str(slot["id"]), timeout=timeout)


class _AsyncCharacters:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/characters", auth=True, query={"cursor": cursor, "limit": limit}, timeout=timeout)

    async def create(self, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("POST", "/v1/characters", auth=True, json_body=body, timeout=timeout)

    async def retrieve(self, character_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", f"/v1/characters/{encode_segment(character_id)}", auth=True, timeout=timeout)

    async def update(self, character_id: str, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("PATCH", f"/v1/characters/{encode_segment(character_id)}", auth=True, json_body=body, timeout=timeout)

    async def delete(self, character_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("DELETE", f"/v1/characters/{encode_segment(character_id)}", auth=True, timeout=timeout)


class _AsyncCredits:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def retrieve(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/credits", auth=True, timeout=timeout)


class _AsyncWebhooks:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/webhook_endpoints", auth=True, query={"cursor": cursor, "limit": limit}, timeout=timeout)

    async def create(self, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("POST", "/v1/webhook_endpoints", auth=True, json_body=body, timeout=timeout)

    async def retrieve(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, timeout=timeout)

    async def update(self, endpoint_id: str, body: dict[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("PATCH", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, json_body=body, timeout=timeout)

    async def delete(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("DELETE", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}", auth=True, timeout=timeout)

    async def rotate_secret(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("POST", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}/rotate_secret", auth=True, timeout=timeout)

    async def test(self, endpoint_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("POST", f"/v1/webhook_endpoints/{encode_segment(endpoint_id)}/test", auth=True, timeout=timeout)

    async def retrieve_default_secret(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", "/v1/webhooks/default/secret", auth=True, timeout=timeout)

    verify_signature = staticmethod(verify_webhook_signature)


class _AsyncEvents:
    def __init__(self, client: AsyncLeap) -> None:
        self._c = client

    async def list(
        self,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        type: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request(
            "GET", "/v1/events", auth=True, query={"cursor": cursor, "limit": limit, "type": type}, timeout=timeout
        )

    async def retrieve(self, event_id: str, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self._c._request("GET", f"/v1/events/{encode_segment(event_id)}", auth=True, timeout=timeout)

    async def list_deliveries(
        self,
        event_id: str,
        *,
        cursor: Optional[str] = None,
        limit: Optional[Union[int, str]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        return await self._c._request(
            "GET",
            f"/v1/events/{encode_segment(event_id)}/deliveries",
            auth=True,
            query={"cursor": cursor, "limit": limit},
            timeout=timeout,
        )

    async def redeliver(
        self,
        event_id: str,
        *,
        endpoint: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if endpoint is not None:
            body["endpoint"] = endpoint
        return await self._c._request(
            "POST", f"/v1/events/{encode_segment(event_id)}/redeliver", auth=True, json_body=body, timeout=timeout
        )


class AsyncLeap:
    """Asynchronous Leap API client."""

    def __init__(
        self,
        api_key: Any = _UNSET,
        *,
        base_url: Optional[str] = None,
        max_retries: int = 2,
        timeout: float = 75.0,
        http_client: Optional[httpx.AsyncClient] = None,
        user_agent: Optional[str] = None,
    ) -> None:
        self._api_key = resolve_api_key(
            None if api_key is _UNSET else api_key,
            explicit_none=(api_key is None),
        )
        self._base_url = resolve_base_url(base_url)
        self._max_retries = max(0, int(max_retries))
        self._default_timeout = float(timeout)
        self._user_agent = f"leap-ai-python/{SDK_VERSION}" + (f" {user_agent}" if user_agent else "")
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(follow_redirects=False)

        self.public_models = _AsyncPublicModels(self)
        self.models = _AsyncModels(self)
        self.quotes = _AsyncQuotes(self)
        self.generations = _AsyncGenerations(self)
        self.batches = _AsyncBatches(self)
        self.files = _AsyncFiles(self)
        self.uploads = _AsyncUploads(self)
        self.characters = _AsyncCharacters(self)
        self.credits = _AsyncCredits(self)
        self.webhooks = _AsyncWebhooks(self)
        self.events = _AsyncEvents(self)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> AsyncLeap:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool,
        json_body: Any = None,
        raw_body: Optional[bytes] = None,
        query: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        idempotent: bool = False,
        idempotency_key: Optional[str] = None,
        generation_id: Optional[str] = None,
        timeout: Optional[float] = None,
        deadline: Optional[float] = None,
    ) -> Any:
        req_headers, json_payload, raw_payload = _prepare_request(
            method=method,
            api_key=self._api_key,
            user_agent=self._user_agent,
            auth=auth,
            json_body=json_body,
            raw_body=raw_body,
            headers=headers,
        )
        url = f"{self._base_url}{path}"
        params = filter_query(query)
        can_retry = method == "GET" or (method == "POST" and idempotent)
        attempts = self._max_retries + 1 if can_retry else 1

        for attempt in range(attempts):
            attempt_timeout = self._default_timeout if timeout is None else float(timeout)
            capped_by_deadline = False
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise _DeadlineExceeded(idempotency_key)
                if rem <= attempt_timeout:
                    attempt_timeout = rem
                    capped_by_deadline = True

            try:
                if deadline is not None:
                    async def _stream_with_deadline() -> tuple[int, httpx.Headers, bytes]:
                        async with self._client.stream(
                            method,
                            url,
                            params=params,
                            headers=req_headers,
                            json=json_payload,
                            content=raw_payload,
                            timeout=attempt_timeout,
                            follow_redirects=False,
                        ) as response:
                            s_code = response.status_code
                            r_headers = response.headers
                            if can_retry and s_code in RETRYABLE_STATUSES and attempt + 1 < attempts:
                                return s_code, r_headers, b""
                            chunks = bytearray()
                            async for chunk in response.aiter_bytes():
                                chunks.extend(chunk)
                                if time.monotonic() >= deadline:
                                    raise _DeadlineExceeded(idempotency_key)
                            return s_code, r_headers, bytes(chunks)

                    rem_wall = deadline - time.monotonic()
                    if rem_wall <= 0:
                        raise _DeadlineExceeded(idempotency_key)
                    try:
                        status_code, resp_headers, body_bytes = await asyncio.wait_for(
                            _stream_with_deadline(),
                            timeout=rem_wall,
                        )
                    except asyncio.TimeoutError:
                        raise _DeadlineExceeded(idempotency_key) from None
                else:
                    response = await self._client.request(
                        method,
                        url,
                        params=params,
                        headers=req_headers,
                        json=json_payload,
                        content=raw_payload,
                        timeout=attempt_timeout,
                        follow_redirects=False,
                    )
                    status_code = response.status_code
                    resp_headers = response.headers
                    body_bytes = response.content
            except _DeadlineExceeded:
                raise
            except httpx.TimeoutException as exc:
                if capped_by_deadline:
                    raise _DeadlineExceeded(idempotency_key) from None
                if attempt + 1 < attempts:
                    delay = compute_backoff_seconds(attempt, None)
                    if deadline is not None:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise _DeadlineExceeded(idempotency_key) from None
                        delay = min(delay, rem)
                    await asyncio.sleep(delay)
                    continue
                raise LeapError(
                    f"Request timed out: {exc}",
                    status=0,
                    error_type="network_error",
                    code="timeout",
                    idempotency_key=idempotency_key,
                    generation_id=generation_id,
                ) from exc
            except httpx.HTTPError as exc:
                if attempt + 1 < attempts:
                    delay = compute_backoff_seconds(attempt, None)
                    if deadline is not None:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise _DeadlineExceeded(idempotency_key) from None
                        delay = min(delay, rem)
                    await asyncio.sleep(delay)
                    continue
                raise LeapError(
                    f"Network error: {exc}",
                    status=0,
                    error_type="network_error",
                    code="network_error",
                    idempotency_key=idempotency_key,
                    generation_id=generation_id,
                ) from exc

            if can_retry and status_code in RETRYABLE_STATUSES and attempt + 1 < attempts:
                delay = compute_backoff_seconds(attempt, resp_headers.get("retry-after"))
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise _DeadlineExceeded(idempotency_key)
                    if delay >= rem:
                        await asyncio.sleep(rem)
                        raise _DeadlineExceeded(idempotency_key)
                await asyncio.sleep(delay)
                continue

            return _handle_response_parts(
                status_code,
                resp_headers,
                body_bytes,
                idempotency_key=idempotency_key,
                generation_id=generation_id,
            )

        raise LeapError("Request failed after retries.", status=0, error_type="network_error", idempotency_key=idempotency_key)

    async def _put_unauthenticated(
        self, url: str, data: bytes, *, headers: Mapping[str, str], timeout: float
    ) -> None:
        valid_url = validate_upload_url(url, self._base_url)
        clean_headers = {k: v for k, v in headers.items() if k.lower() not in STRIPPED_UNAUTH_HEADERS}
        req = httpx.Request(
            "PUT",
            valid_url,
            content=data,
            headers=clean_headers,
            extensions={"timeout": httpx.Timeout(timeout).as_dict()},
        )
        try:
            resp = await self._client.send(req, auth=None, follow_redirects=False)
        except httpx.TimeoutException as exc:
            raise LeapError(f"Upload timed out: {exc}", status=0, error_type="network_error", code="timeout") from exc
        except httpx.HTTPError as exc:
            raise LeapError(f"Upload failed: {exc}", status=0, error_type="network_error", code="network_error") from exc
        if not resp.is_success:
            raise LeapError(f"Signed upload PUT returned HTTP {resp.status_code}.", status=resp.status_code)

    async def _download_unauthenticated(self, raw_url: str, *, timeout: Optional[float], max_bytes: int) -> bytes:
        if max_bytes < 0:
            raise ValueError("max_bytes must be non-negative.")
        first_url = validate_download_url(raw_url, self._base_url)
        eff_timeout = self._default_timeout if timeout is None else float(timeout)
        req_headers = {"user-agent": self._user_agent, "accept-encoding": "identity"}
        ext = {"timeout": httpx.Timeout(eff_timeout).as_dict()}
        resp: Optional[httpx.Response] = None
        try:
            resp = await self._client.send(
                httpx.Request("GET", first_url, headers=req_headers, extensions=ext),
                auth=None,
                follow_redirects=False,
                stream=True,
            )
            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location")
                status_code = resp.status_code
                await resp.aclose()
                resp = None
                if not loc:
                    raise LeapError(f"Download redirect HTTP {status_code} missing Location.", status=status_code)
                next_url = validate_download_redirect(loc, first_url, self._base_url)
                resp = await self._client.send(
                    httpx.Request("GET", next_url, headers=req_headers, extensions=ext),
                    auth=None,
                    follow_redirects=False,
                    stream=True,
                )
                if 300 <= resp.status_code < 400:
                    raise LeapError(
                        "Refused second redirect during output download.",
                        status=resp.status_code,
                        code="redirect_not_allowed",
                    )
            return await _read_bounded_async(resp, max_bytes)
        except httpx.TimeoutException as exc:
            raise LeapError(f"Download timed out: {exc}", status=0, error_type="network_error", code="timeout") from exc
        except httpx.HTTPError as exc:
            raise LeapError(f"Download failed: {exc}", status=0, error_type="network_error", code="network_error") from exc
        finally:
            if resp is not None:
                await resp.aclose()
