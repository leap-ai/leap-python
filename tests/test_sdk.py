"""Comprehensive sync & async test suite for the Leap Python SDK."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import io
import math
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from leap_ai import (
    AsyncLeap,
    Leap,
    LeapError,
    LeapGenerationError,
    LeapTimeoutError,
    LeapWebhookVerificationError,
    __version__,
    verify_webhook_signature,
)
from leap_ai._transport import SDK_VERSION


def test_public_models_without_api_key_sends_no_auth_header() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"data": [{"id": "google/nano-banana-3"}]})

    with Leap(api_key=None, http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        res = client.public_models.list()
        assert res["data"][0]["id"] == "google/nano-banana-3"
        assert "x-api-key" not in {k.lower() for k in seen[0].headers}

        with pytest.raises(LeapError) as exc_info:
            client.credits.retrieve()
        assert exc_info.value.status == 401
        assert len(seen) == 1


def test_base_url_refuses_plaintext_remote_and_embedded_credentials() -> None:
    with pytest.raises(ValueError, match="insecure base_url"):
        Leap(api_key="leap_x", base_url="http://api.tryleap.ai")
    with pytest.raises(ValueError, match="embedded credentials"):
        Leap(api_key="leap_x", base_url="https://user:pass@api.tryleap.ai")
    with Leap(api_key=None, base_url="http://127.0.0.1:4321/") as client:
        assert client._base_url == "http://127.0.0.1:4321"


def test_authenticated_requests_refuse_redirects_and_never_forward_api_key() -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"location": "https://evil.example.com/steal"})

    with Leap(api_key="leap_secret_123", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        with pytest.raises(LeapError) as exc_info:
            client.credits.retrieve()
        assert exc_info.value.code == "redirect_not_allowed"
        assert calls == 1


def test_generations_run_retries_429_with_same_idempotency_key_and_polls_to_succeeded() -> None:
    seen_keys: list[str] = []
    create_attempts = 0
    poll_attempts = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal create_attempts, poll_attempts
        if req.url.path == "/v1/generations" and req.method == "POST":
            create_attempts += 1
            seen_keys.append(req.headers["idempotency-key"])
            if create_attempts == 1:
                return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "Rate limited"}})
            return httpx.Response(201, json={"id": "gen_py_1", "status": "queued", "output": []})
        if req.url.path == "/v1/generations/gen_py_1" and req.method == "GET":
            poll_attempts += 1
            if poll_attempts == 1:
                return httpx.Response(200, json={"id": "gen_py_1", "status": "running", "output": []})
            return httpx.Response(
                200,
                json={
                    "id": "gen_py_1",
                    "status": "succeeded",
                    "output": [{"url": "https://api.tryleap.ai/files/gen_py_1.png"}],
                },
            )
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        gen = client.generations.run(model="google/nano-banana-3", input={"prompt": "Alpine lake"})
        assert gen["status"] == "succeeded"
        assert create_attempts == 2
        assert len(seen_keys) == 2 and seen_keys[0] == seen_keys[1]
        assert poll_attempts == 2


def test_non_idempotent_post_patch_delete_are_never_retried() -> None:
    counts = {"POST": 0, "PATCH": 0, "DELETE": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counts[req.method] += 1
        return httpx.Response(503, json={"error": {"message": "Unavailable"}})

    with Leap(api_key="leap_secret", max_retries=2, http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        with pytest.raises(LeapError):
            client.quotes.create(model="google/nano-banana-3", input={"prompt": "x"})
        with pytest.raises(LeapError):
            client.characters.update("chr_1", {"name": "New"})
        with pytest.raises(LeapError):
            client.files.delete("file_1")
    assert counts == {"POST": 1, "PATCH": 1, "DELETE": 1}


def test_run_enforces_shared_deadline_and_exposes_idempotency_key_and_generation_id() -> None:
    def hanging_create(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/generations":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(hanging_create))) as client:
        with pytest.raises(LeapTimeoutError) as exc_info:
            client.generations.run(
                model="google/nano-banana-3",
                input={"prompt": "Lake"},
                idempotency_key="fixed-idem-key",
                timeout=0.1,
            )
        assert exc_info.value.idempotency_key == "fixed-idem-key"
        assert exc_info.value.generation_id is None

    def stalled_poll(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/generations" and req.method == "POST":
            return httpx.Response(201, json={"id": "gen_slow_1", "status": "running", "output": []})
        return httpx.Response(200, json={"id": "gen_slow_1", "status": "running", "output": []})

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(stalled_poll))) as client:
        with pytest.raises(LeapTimeoutError) as exc_info2:
            client.generations.run(
                model="kling/kling-4.0",
                input={"prompt": "Ocean", "duration": 5},
                idempotency_key="fixed-idem-2",
                timeout=0.25,
            )
        assert exc_info2.value.generation_id == "gen_slow_1"
        assert exc_info2.value.idempotency_key == "fixed-idem-2"


def test_failed_generation_raises_leap_generation_error() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={"id": "gen_fail_1", "status": "failed", "error": {"code": "safety", "message": "Blocked"}, "output": []},
        )

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        with pytest.raises(LeapGenerationError) as exc_info:
            client.generations.run(model="google/nano-banana-3", input={"prompt": "x"})
        assert exc_info.value.generation["id"] == "gen_fail_1"


def test_upload_media_3_step_flow_never_sends_api_key_on_put() -> None:
    steps: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/uploads" and req.method == "POST":
            steps.append("create")
            assert req.headers.get("x-api-key") == "leap_secret"
            return httpx.Response(
                201,
                json={
                    "id": "upl_1",
                    "upload_url": "https://abc.public.blob.vercel-storage.com/slot",
                    "upload_headers": {"x-content-type": "video/mp4", "x-vercel-blob-access": "private"},
                },
            )
        if str(req.url) == "https://abc.public.blob.vercel-storage.com/slot" and req.method == "PUT":
            steps.append("put")
            assert "x-api-key" not in {k.lower() for k in req.headers}
            assert "authorization" not in {k.lower() for k in req.headers}
            assert req.headers.get("x-content-type") == "video/mp4"
            assert req.content == b"video-bytes"
            return httpx.Response(200)
        if req.url.path == "/v1/uploads/upl_1/complete" and req.method == "POST":
            steps.append("complete")
            return httpx.Response(200, json={"id": "file_v1", "bytes": 11, "content_type": "video/mp4"})
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        res = client.uploads.upload_media(b"video-bytes", content_type="video/mp4", filename="clip.mp4")
        assert res["id"] == "file_v1"
        assert steps == ["create", "put", "complete"]


def test_download_output_allows_1_hop_https_redirect_without_auth_and_blocks_ssrf_and_html() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "x-api-key" not in {k.lower() for k in req.headers}
        if str(req.url) == "https://api.tryleap.ai/files/ok":
            return httpx.Response(302, headers={"location": "https://abc.public.blob.vercel-storage.com/out.png"})
        if str(req.url) == "https://abc.public.blob.vercel-storage.com/out.png":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNGDATA")
        if str(req.url) == "https://api.tryleap.ai/files/evil":
            return httpx.Response(302, headers={"location": "https://evil.example.com/steal"})
        if str(req.url) == "https://api.tryleap.ai/files/html":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>bad</html>")
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        data = client.generations.download_output("https://api.tryleap.ai/files/ok")
        assert data == b"\x89PNGDATA"

        with pytest.raises(LeapError, match="untrusted origin"):
            client.generations.download_output("https://api.tryleap.ai/files/evil")

        with pytest.raises(LeapError, match="HTML"):
            client.generations.download_output("https://api.tryleap.ai/files/html")


def test_verify_webhook_signature_bom_rotation_and_tolerance() -> None:
    raw_secret = b"0123456789abcdef0123456789abcdef"
    whsec = "whsec_" + base64.b64encode(raw_secret).decode("ascii")
    payload = b"\xef\xbb\xbf{\"id\":\"evt_1\",\"type\":\"generation.succeeded\"}"
    ts = str(int(time.time()))
    msg_id = "msg_test_1"
    sig = base64.b64encode(
        hmac.new(raw_secret, f"{msg_id}.{ts}.".encode("utf-8") + payload, hashlib.sha256).digest()
    ).decode("ascii")
    headers = {
        "webhook-id": msg_id,
        "webhook-timestamp": ts,
        "webhook-signature": f"v1,{sig}",
    }

    assert verify_webhook_signature(payload, headers, whsec) is True
    # Key rotation: old secret first, active secret second
    assert verify_webhook_signature(payload, headers, ["whsec_" + base64.b64encode(b"old-secret").decode(), whsec]) is True

    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, headers, "whsec_" + base64.b64encode(b"wrong").decode())

    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, headers, whsec, tolerance_seconds=math.nan)

    stale_headers = {**headers, "webhook-timestamp": "1000000000"}
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, stale_headers, whsec, tolerance_seconds=300)


@pytest.mark.asyncio
async def test_async_client_public_and_run_flow() -> None:
    seen_idem: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/public/models":
            return httpx.Response(200, json={"data": [{"id": "kling/kling-4.0"}]})
        if req.url.path == "/v1/generations" and req.method == "POST":
            seen_idem.append(req.headers.get("idempotency-key", ""))
            return httpx.Response(
                201,
                json={"id": "gen_async_1", "status": "succeeded", "output": [{"url": "https://api.tryleap.ai/files/a.mp4"}]},
            )
        return httpx.Response(404)

    async with AsyncLeap(api_key="leap_async_secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))) as client:
        models = await client.public_models.list()
        assert models["data"][0]["id"] == "kling/kling-4.0"
        gen = await client.generations.run(
            model="kling/kling-4.0",
            input={"prompt": "Ocean", "duration": 5},
            idempotency_key="async-idem-1",
        )
        assert gen["id"] == "gen_async_1"
        assert seen_idem == ["async-idem-1"]


def test_download_output_streams_and_aborts_on_oversize_and_gzip_bomb_sync() -> None:
    yielded_chunks = 0

    class InfiniteStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal yielded_chunks
            for _ in range(1000):
                yielded_chunks += 1
                yield b"X" * 65536

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(b"A" * (10 * 1024 * 1024))
    gzip_bomb = buf.getvalue()

    class GzipBombStream(httpx.SyncByteStream):
        def __iter__(self):
            for i in range(0, len(gzip_bomb), 4096):
                yield gzip_bomb[i : i + 4096]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/files/cl":
            return httpx.Response(200, headers={"content-type": "image/png", "content-length": "9999999"}, stream=InfiniteStream())
        if req.url.path == "/files/chunked":
            return httpx.Response(200, headers={"content-type": "image/png"}, stream=InfiniteStream())
        if req.url.path == "/files/bomb":
            return httpx.Response(200, headers={"content-type": "application/octet-stream", "content-encoding": "gzip"}, stream=GzipBombStream())
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        with pytest.raises(LeapError) as e_cl:
            client.generations.download_output("https://api.tryleap.ai/files/cl", max_bytes=1024)
        assert e_cl.value.code == "max_bytes_exceeded"
        assert yielded_chunks == 0

        with pytest.raises(LeapError) as e_ch:
            client.generations.download_output("https://api.tryleap.ai/files/chunked", max_bytes=1024)
        assert e_ch.value.code == "max_bytes_exceeded"
        assert yielded_chunks <= 2

        with pytest.raises(LeapError) as e_bomb:
            client.generations.download_output("https://api.tryleap.ai/files/bomb", max_bytes=1024 * 1024)
        assert e_bomb.value.code == "max_bytes_exceeded"


@pytest.mark.asyncio
async def test_download_output_streams_and_aborts_on_oversize_and_gzip_bomb_async() -> None:
    yielded_chunks = 0

    class AsyncInfiniteStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal yielded_chunks
            for _ in range(1000):
                yielded_chunks += 1
                yield b"Y" * 65536

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(b"B" * (10 * 1024 * 1024))
    gzip_bomb = buf.getvalue()

    class AsyncGzipBombStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0, len(gzip_bomb), 4096):
                yield gzip_bomb[i : i + 4096]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/files/chunked":
            return httpx.Response(200, headers={"content-type": "image/png"}, stream=AsyncInfiniteStream())
        if req.url.path == "/files/bomb":
            return httpx.Response(200, headers={"content-type": "application/octet-stream", "content-encoding": "gzip"}, stream=AsyncGzipBombStream())
        return httpx.Response(404)

    async with AsyncLeap(api_key="leap_secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))) as client:
        with pytest.raises(LeapError) as e_ch:
            await client.generations.download_output("https://api.tryleap.ai/files/chunked", max_bytes=1024)
        assert e_ch.value.code == "max_bytes_exceeded"
        assert yielded_chunks <= 2

        with pytest.raises(LeapError) as e_bomb:
            await client.generations.download_output("https://api.tryleap.ai/files/bomb", max_bytes=1024 * 1024)
        assert e_bomb.value.code == "max_bytes_exceeded"


def test_caller_http_client_headers_and_auth_never_leak_to_storage_put_or_download() -> None:
    leaked: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/uploads" and req.method == "POST":
            return httpx.Response(
                201,
                json={
                    "id": "upl_iso",
                    "upload_url": "https://abc.public.blob.vercel-storage.com/put-here",
                    "upload_headers": {"x-content-type": "video/mp4", "cookie": "bad=1", "authorization": "Bearer bad"},
                },
            )
        if str(req.url) == "https://abc.public.blob.vercel-storage.com/put-here":
            leaked.append({k.lower(): v for k, v in req.headers.items()})
            return httpx.Response(200)
        if req.url.path == "/v1/uploads/upl_iso/complete":
            return httpx.Response(200, json={"id": "file_iso"})
        if str(req.url) == "https://abc.public.blob.vercel-storage.com/out.png":
            leaked.append({k.lower(): v for k, v in req.headers.items()})
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"PNG")
        return httpx.Response(404)

    custom_client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"authorization": "Bearer CALLER_SECRET", "x-internal": "LEAK"},
        auth=("caller_user", "caller_pass"),
    )
    with Leap(api_key="leap_secret", http_client=custom_client) as client:
        client.uploads.upload_media(b"123", content_type="video/mp4", filename="a.mp4")
        assert client.generations.download_output("https://abc.public.blob.vercel-storage.com/out.png") == b"PNG"

    assert len(leaked) == 2
    for hdrs in leaked:
        assert "authorization" not in hdrs
        assert "x-api-key" not in hdrs
        assert "x-internal" not in hdrs
        assert "cookie" not in hdrs


def test_run_hard_deadline_stops_slow_drip_and_malformed_200_preserves_idempotency_key() -> None:
    class SlowDripStream(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(40):
                time.sleep(0.05)
                yield b" "

    def drip_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(201, headers={"content-type": "application/json"}, stream=SlowDripStream())

    t0 = time.monotonic()
    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(drip_handler))) as client:
        with pytest.raises(LeapTimeoutError) as exc_info:
            client.generations.run(
                model="google/nano-banana-3",
                input={"prompt": "x"},
                idempotency_key="drip-key-1",
                timeout=0.2,
            )
    elapsed = time.monotonic() - t0
    assert elapsed < 0.8
    assert exc_info.value.idempotency_key == "drip-key-1"

    def malformed_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(malformed_handler))) as client:
        with pytest.raises(LeapError) as exc_bad:
            client.generations.run(model="google/nano-banana-3", input={"prompt": "x"}, idempotency_key="bad-200-key")
        assert exc_bad.value.idempotency_key == "bad-200-key"
        assert exc_bad.value.code == "invalid_response"


@pytest.mark.asyncio
async def test_async_run_hard_deadline_stops_slow_drip_and_generation_error_carries_key() -> None:
    class AsyncSlowDripStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(40):
                await asyncio.sleep(0.05)
                yield b" "

    def drip_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(201, headers={"content-type": "application/json"}, stream=AsyncSlowDripStream())

    t0 = time.monotonic()
    async with AsyncLeap(api_key="leap_secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(drip_handler))) as client:
        with pytest.raises(LeapTimeoutError) as exc_info:
            await client.generations.run(
                model="google/nano-banana-3",
                input={"prompt": "x"},
                idempotency_key="async-drip-key",
                timeout=0.2,
            )
    assert time.monotonic() - t0 < 0.8
    assert exc_info.value.idempotency_key == "async-drip-key"

    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"id": "gen_f", "status": "failed", "error": {"message": "Blocked"}})

    async with AsyncLeap(api_key="leap_secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(fail_handler))) as client:
        with pytest.raises(LeapGenerationError) as exc_gen:
            await client.generations.run(model="google/nano-banana-3", input={"prompt": "x"}, idempotency_key="fail-idem")
        assert exc_gen.value.idempotency_key == "fail-idem"


def test_webhook_hostile_inputs_and_zero_tolerance() -> None:
    raw_secret = b"0123456789abcdef0123456789abcdef"
    whsec = "whsec_" + base64.b64encode(raw_secret).decode("ascii")
    payload = b'{"id":"evt_1"}'
    old_ts = "1000000000"
    sig = base64.b64encode(hmac.new(raw_secret, f"msg_1.{old_ts}.".encode() + payload, hashlib.sha256).digest()).decode("ascii")
    valid_old_headers = {"webhook-id": "msg_1", "webhook-timestamp": old_ts, "webhook-signature": f"v1,{sig}"}

    # tolerance_seconds=0 MUST still enforce exact second (not disable checking)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, valid_old_headers, whsec, tolerance_seconds=0, now_seconds=1000000005.0)
    assert verify_webhook_signature(payload, valid_old_headers, whsec, tolerance_seconds=0, now_seconds=1000000000.0) is True
    assert verify_webhook_signature(payload, valid_old_headers, whsec, tolerance_seconds=None) is True

    # Hostile inputs all raise LeapWebhookVerificationError (never ValueError/OverflowError/TypeError/AttributeError)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, valid_old_headers, whsec, now_seconds=math.nan)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, {**valid_old_headers, "webhook-timestamp": "²"}, whsec)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, {**valid_old_headers, "webhook-timestamp": "9" * 400}, whsec)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, {**valid_old_headers, "webhook-signature": "v1,é"}, whsec, tolerance_seconds=None)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, valid_old_headers, b"raw-bytes-secret", tolerance_seconds=None)  # type: ignore[arg-type]
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature("bad-\ud800-surrogate", valid_old_headers, whsec, tolerance_seconds=None)
    with pytest.raises(LeapWebhookVerificationError):
        verify_webhook_signature(payload, {**valid_old_headers, "webhook-id": "bad-\ud800"}, whsec, tolerance_seconds=None)


def test_upload_url_and_malformed_download_url_raise_leap_error_and_version_matches_pyproject() -> None:
    def http_upload_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/uploads":
            return httpx.Response(201, json={"id": "upl_bad", "upload_url": "http://storage.example.com/put", "upload_headers": {}})
        return httpx.Response(404)

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(http_upload_handler))) as client:
        with pytest.raises(LeapError) as e_up:
            client.uploads.upload_media(b"abc", content_type="video/mp4")
        assert e_up.value.code == "invalid_url"

        for bad_url in (
            "https://[::1].tryleap.ai/a",
            "https://api.tryleap.ai:badport/1.png",
            "https://.tryleap.ai/1.png",
            "https://@api.tryleap.ai/1.png",
        ):
            with pytest.raises(LeapError) as e_dl:
                client.generations.download_output(bad_url)
            assert e_dl.value.code == "invalid_url"

        with pytest.raises(ValueError):
            client.generations.run(model="google/nano-banana-3", input={"prompt": "x"}, timeout=math.nan)

    pyproject_text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, re.MULTILINE)
    assert match is not None
    assert SDK_VERSION == __version__ == match.group(1)
    assert "License :: OSI Approved :: MIT License" not in pyproject_text


@pytest.mark.asyncio
async def test_download_refuses_multi_and_unsupported_content_encoding_and_nan_timeout() -> None:
    class MultiEncodedStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"not-even-decoded"

    class AsyncMultiEncodedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"not-even-decoded"

    def sync_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-encoding": "gzip, gzip"}, stream=MultiEncodedStream())

    async def async_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-encoding": "br"}, stream=AsyncMultiEncodedStream())

    with Leap(api_key="leap_secret", http_client=httpx.Client(transport=httpx.MockTransport(sync_handler))) as client:
        with pytest.raises(LeapError) as exc_sync:
            client.generations.download_output("https://api.tryleap.ai/v1/files/f1", max_bytes=1024)
        assert exc_sync.value.code == "unsupported_content_encoding"

    async with AsyncLeap(api_key="leap_secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(async_handler))) as client:
        with pytest.raises(LeapError) as exc_async:
            await client.generations.download_output("https://api.tryleap.ai/v1/files/f1", max_bytes=1024)
        assert exc_async.value.code == "unsupported_content_encoding"
        with pytest.raises(ValueError):
            await client.generations.run(model="google/nano-banana-3", input={"prompt": "x"}, timeout=math.nan)
