#!/usr/bin/env python3
"""Verify OpenAPI types and wire-level method parity directly against openapi.json (sync + async)."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_types  # noqa: E402
from leap_ai import COVERED_OPERATIONS, AsyncLeap, Leap  # noqa: E402

LIVE_OPENAPI_URL = "https://www.tryleap.ai/docs/openapi.json"
SPEC_PATH = ROOT / "openapi" / "openapi.json"
GENERATED_PATH = ROOT / "src" / "leap_ai" / "_generated_types.py"


def _load_spec(check_live: bool) -> dict[str, Any]:
    local_spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    if check_live:
        resp = httpx.get(LIVE_OPENAPI_URL, timeout=30.0)
        resp.raise_for_status()
        live_spec = resp.json()
        if live_spec != local_spec:
            raise AssertionError(
                "Live OpenAPI spec at https://www.tryleap.ai/docs/openapi.json drifted from openapi/openapi.json. "
                "Update openapi/openapi.json and run python3 scripts/generate_types.py."
            )
    return local_spec


def _verify_generated_file(spec: dict[str, Any]) -> None:
    expected = generate_types.generate_source(spec)
    actual = GENERATED_PATH.read_text(encoding="utf-8")
    if actual != expected:
        raise AssertionError(
            "src/leap_ai/_generated_types.py drifted from openapi/openapi.json. "
            "Run python3 scripts/generate_types.py."
        )


def _resolve_ref(spec: dict[str, Any], obj: Any) -> Any:
    seen: set[str] = set()
    while isinstance(obj, dict) and "$ref" in obj:
        ref = str(obj["$ref"])
        if ref in seen or not ref.startswith("#/"):
            break
        seen.add(ref)
        cur: Any = spec
        for part in ref[2:].split("/"):
            cur = cur[part]
        obj = cur
    return obj


def _path_template_regex(path_template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^}]+\})", path_template)
    regex = "^"
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            regex += r"[^/]+"
        else:
            regex += re.escape(part)
    regex += "$"
    return re.compile(regex)


def _extract_spec_ops(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    ops: dict[str, dict[str, Any]] = {}
    for path_str, path_item in spec.get("paths", {}).items():
        if not isinstance(path_item, dict):
            continue
        shared_params = path_item.get("parameters", []) if isinstance(path_item.get("parameters"), list) else []
        for method, op in path_item.items():
            if not isinstance(op, dict) or "operationId" not in op:
                continue
            op_id = str(op["operationId"])
            auth = False if op.get("security") == [] else True

            all_params = list(shared_params) + (op.get("parameters", []) if isinstance(op.get("parameters"), list) else [])
            query_params: set[str] = set()
            required_query_params: set[str] = set()
            header_params: set[str] = set()
            required_header_params: set[str] = set()
            for raw_p in all_params:
                p = _resolve_ref(spec, raw_p)
                if not isinstance(p, dict):
                    continue
                loc = p.get("in")
                name = str(p.get("name", ""))
                is_req = bool(p.get("required", False))
                if loc == "query":
                    query_params.add(name)
                    if is_req:
                        required_query_params.add(name)
                elif loc == "header":
                    header_params.add(name.lower())
                    if is_req:
                        required_header_params.add(name.lower())

            req_body = _resolve_ref(spec, op.get("requestBody")) or {}
            content = req_body.get("content", {}) if isinstance(req_body, dict) else {}
            content_types = sorted(content.keys())
            json_required_fields: set[str] = set()
            json_allowed_fields: set[str] = set()
            if "application/json" in content and isinstance(content["application/json"], dict):
                schema = _resolve_ref(spec, content["application/json"].get("schema"))
                if isinstance(schema, dict):
                    for req_f in schema.get("required", []) or []:
                        json_required_fields.add(str(req_f))
                    props = schema.get("properties", {})
                    if isinstance(props, dict):
                        json_allowed_fields.update(str(k) for k in props.keys())

            ops[op_id] = {
                "method": method.upper(),
                "path": path_str,
                "path_regex": _path_template_regex(path_str),
                "auth": auth,
                "query_params": query_params,
                "required_query_params": required_query_params,
                "header_params": header_params,
                "required_header_params": required_header_params,
                "request_body_required": bool(req_body.get("required", False)) if isinstance(req_body, dict) else False,
                "content_types": content_types,
                "json_required_fields": json_required_fields,
                "json_allowed_fields": json_allowed_fields,
            }
    return ops


def _make_recorder() -> tuple[list[dict[str, Any]], httpx.MockTransport]:
    recorded: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(
            {
                "method": request.method,
                "path": request.url.raw_path.split(b"?", 1)[0].decode("ascii"),
                "query": parse_qs(request.url.query.decode("utf-8")),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "content": request.content,
            }
        )
        return httpx.Response(200, json={"ok": True, "id": "res_1", "data": []})

    return recorded, httpx.MockTransport(handler)


def _wire_cases() -> list[dict[str, Any]]:
    return [
        {"op": "listPublicModels", "method": "GET", "path": "/v1/public/models", "auth": False, "call": lambda c: c.public_models.list()},
        {"op": "retrievePublicModel", "method": "GET", "path": "/v1/public/models/google/nano-banana-3", "auth": False, "call": lambda c: c.public_models.retrieve("google/nano-banana-3")},
        {"op": "retrievePublicModel", "method": "GET", "path": "/v1/public/models/leap/product-photo%401", "auth": False, "call": lambda c: c.public_models.retrieve("leap", "product-photo@1")},
        {"op": "listModels", "method": "GET", "path": "/v1/models", "auth": True, "call": lambda c: c.models.list()},
        {"op": "retrieveModel", "method": "GET", "path": "/v1/models/kling/kling-4.0", "auth": True, "call": lambda c: c.models.retrieve("kling", "kling-4.0")},
        {"op": "createQuote", "method": "POST", "path": "/v1/quotes", "auth": True, "json": {"model": "google/nano-banana-3", "input": {"prompt": "Lake"}}, "call": lambda c: c.quotes.create(model="google/nano-banana-3", input={"prompt": "Lake"})},
        {"op": "createGeneration", "method": "POST", "path": "/v1/generations", "auth": True, "json": {"model": "google/nano-banana-3", "input": {"prompt": "Dawn"}}, "call": lambda c: c.generations.create(model="google/nano-banana-3", input={"prompt": "Dawn"})},
        {"op": "retrieveGeneration", "method": "GET", "path": "/v1/generations/gen_42", "auth": True, "call": lambda c: c.generations.retrieve("gen_42")},
        {"op": "listGenerations", "method": "GET", "path": "/v1/generations", "auth": True, "query": {"limit": ["5"], "status": ["succeeded"], "model": ["google/nano-banana-3"]}, "call": lambda c: c.generations.list(limit=5, status="succeeded", model="google/nano-banana-3")},
        {"op": "cancelGeneration", "method": "POST", "path": "/v1/generations/gen_42/cancel", "auth": True, "call": lambda c: c.generations.cancel("gen_42")},
        {"op": "keepGenerationOutput", "method": "POST", "path": "/v1/generations/gen_42/outputs/2/file", "auth": True, "call": lambda c: c.generations.keep_output("gen_42", 2)},
        {"op": "createBatch", "method": "POST", "path": "/v1/batches", "auth": True, "json": {"requests": [{"model": "google/nano-banana-3", "input": {"prompt": "A"}}]}, "call": lambda c: c.batches.create(requests=[{"model": "google/nano-banana-3", "input": {"prompt": "A"}}])},
        {"op": "retrieveBatch", "method": "GET", "path": "/v1/batches/batch_9", "auth": True, "call": lambda c: c.batches.retrieve("batch_9")},
        {"op": "uploadFile", "method": "POST", "path": "/v1/files", "auth": True, "query": {"filename": ["pic.png"]}, "content_type": "image/png", "raw": b"\x89PNG", "call": lambda c: c.files.upload_image(b"\x89PNG", content_type="image/png", filename="pic.png")},
        {"op": "retrieveFile", "method": "GET", "path": "/v1/files/file_7", "auth": True, "call": lambda c: c.files.retrieve("file_7")},
        {"op": "deleteFile", "method": "DELETE", "path": "/v1/files/file_7", "auth": True, "call": lambda c: c.files.delete("file_7")},
        {"op": "createUpload", "method": "POST", "path": "/v1/uploads", "auth": True, "json": {"content_type": "video/mp4", "bytes": 1024, "filename": "clip.mp4"}, "call": lambda c: c.uploads.create(content_type="video/mp4", bytes=1024, filename="clip.mp4")},
        {"op": "completeUpload", "method": "POST", "path": "/v1/uploads/upl_8/complete", "auth": True, "json": {}, "call": lambda c: c.uploads.complete("upl_8")},
        {"op": "listCharacters", "method": "GET", "path": "/v1/characters", "auth": True, "query": {"cursor": ["cur_1"], "limit": ["10"]}, "call": lambda c: c.characters.list(cursor="cur_1", limit=10)},
        {"op": "createCharacter", "method": "POST", "path": "/v1/characters", "auth": True, "json": {"name": "Ada", "images": ["file_1"]}, "call": lambda c: c.characters.create({"name": "Ada", "images": ["file_1"]})},
        {"op": "retrieveCharacter", "method": "GET", "path": "/v1/characters/chr_3", "auth": True, "call": lambda c: c.characters.retrieve("chr_3")},
        {"op": "updateCharacter", "method": "PATCH", "path": "/v1/characters/chr_3", "auth": True, "json": {"name": "Ada B"}, "call": lambda c: c.characters.update("chr_3", {"name": "Ada B"})},
        {"op": "deleteCharacter", "method": "DELETE", "path": "/v1/characters/chr_3", "auth": True, "call": lambda c: c.characters.delete("chr_3")},
        {"op": "retrieveCredits", "method": "GET", "path": "/v1/credits", "auth": True, "call": lambda c: c.credits.retrieve()},
        {"op": "listWebhookEndpoints", "method": "GET", "path": "/v1/webhook_endpoints", "auth": True, "query": {"limit": ["20"]}, "call": lambda c: c.webhooks.list(limit=20)},
        {"op": "createWebhookEndpoint", "method": "POST", "path": "/v1/webhook_endpoints", "auth": True, "json": {"url": "https://example.com/hook", "events": ["generation.succeeded"]}, "call": lambda c: c.webhooks.create({"url": "https://example.com/hook", "events": ["generation.succeeded"]})},
        {"op": "retrieveWebhookEndpoint", "method": "GET", "path": "/v1/webhook_endpoints/wh_5", "auth": True, "call": lambda c: c.webhooks.retrieve("wh_5")},
        {"op": "updateWebhookEndpoint", "method": "PATCH", "path": "/v1/webhook_endpoints/wh_5", "auth": True, "json": {"disabled": False}, "call": lambda c: c.webhooks.update("wh_5", {"disabled": False})},
        {"op": "deleteWebhookEndpoint", "method": "DELETE", "path": "/v1/webhook_endpoints/wh_5", "auth": True, "call": lambda c: c.webhooks.delete("wh_5")},
        {"op": "rotateWebhookSecret", "method": "POST", "path": "/v1/webhook_endpoints/wh_5/rotate_secret", "auth": True, "call": lambda c: c.webhooks.rotate_secret("wh_5")},
        {"op": "testWebhookEndpoint", "method": "POST", "path": "/v1/webhook_endpoints/wh_5/test", "auth": True, "call": lambda c: c.webhooks.test("wh_5")},
        {"op": "retrieveDefaultWebhookSecret", "method": "GET", "path": "/v1/webhooks/default/secret", "auth": True, "call": lambda c: c.webhooks.retrieve_default_secret()},
        {"op": "listEvents", "method": "GET", "path": "/v1/events", "auth": True, "query": {"type": ["generation.succeeded"], "limit": ["15"]}, "call": lambda c: c.events.list(type="generation.succeeded", limit=15)},
        {"op": "retrieveEvent", "method": "GET", "path": "/v1/events/evt_6", "auth": True, "call": lambda c: c.events.retrieve("evt_6")},
        {"op": "listEventDeliveries", "method": "GET", "path": "/v1/events/evt_6/deliveries", "auth": True, "query": {"cursor": ["c2"]}, "call": lambda c: c.events.list_deliveries("evt_6", cursor="c2")},
        {"op": "redeliverEvent", "method": "POST", "path": "/v1/events/evt_6/redeliver", "auth": True, "json": {"endpoint": "we_5"}, "call": lambda c: c.events.redeliver("evt_6", endpoint="we_5")},
    ]


def _assert_wire_match(case: dict[str, Any], rec: dict[str, Any], spec_op: dict[str, Any], mode: str) -> None:
    op_id = case["op"]
    # 1. Validate directly against OpenAPI spec (catches spec mutations even after regenerating types)
    assert rec["method"] == spec_op["method"] == case["method"], f"[{mode}] {op_id} method mismatch: {rec['method']} != {spec_op['method']}"
    assert spec_op["path_regex"].match(rec["path"]), f"[{mode}] {op_id} path {rec['path']!r} does not match spec template {spec_op['path']!r}"
    assert rec["path"] == case["path"], f"[{mode}] {op_id} path mismatch: {rec['path']} != {case['path']}"

    has_key = "x-api-key" in rec["headers"]
    assert has_key == spec_op["auth"] == case["auth"], f"[{mode}] {op_id} auth mismatch"

    sent_query_keys = set(rec["query"].keys())
    unknown_query = sent_query_keys - spec_op["query_params"]
    assert not unknown_query, f"[{mode}] {op_id} sent query param(s) not in OpenAPI spec: {sorted(unknown_query)}"
    missing_req_query = spec_op["required_query_params"] - sent_query_keys
    assert not missing_req_query, f"[{mode}] {op_id} missing required OpenAPI query param(s): {sorted(missing_req_query)}"
    if "query" in case:
        assert rec["query"] == case["query"], f"[{mode}] {op_id} query mismatch: {rec['query']} != {case['query']}"

    # Header parameters declared in spec: enforce required ones AND if SDK sends idempotency-key, spec must declare it
    sent_headers = set(rec["headers"].keys())
    missing_req_headers = spec_op["required_header_params"] - sent_headers
    assert not missing_req_headers, f"[{mode}] {op_id} missing required OpenAPI header(s): {sorted(missing_req_headers)}"
    if "idempotency-key" in sent_headers:
        assert "idempotency-key" in spec_op["header_params"], f"[{mode}] {op_id} sent idempotency-key not declared in OpenAPI headers {sorted(spec_op['header_params'])}"

    # Request body content-type & JSON required/allowed fields against OpenAPI spec
    sent_ct = (rec["headers"].get("content-type") or "").split(";")[0].strip().lower()
    if spec_op["content_types"]:
        if spec_op["request_body_required"] or rec["content"]:
            assert sent_ct in spec_op["content_types"], (
                f"[{mode}] {op_id} content-type {sent_ct!r} not in OpenAPI spec {spec_op['content_types']}"
            )
    elif rec["content"]:
        raise AssertionError(f"[{mode}] {op_id} sent body bytes but OpenAPI spec defines no requestBody")

    if "json" in case:
        assert sent_ct == "application/json", f"[{mode}] {op_id} content-type mismatch: {sent_ct!r}"
        parsed_body = json.loads(rec["content"].decode("utf-8"))
        assert parsed_body == case["json"], f"[{mode}] {op_id} JSON body mismatch"
        if isinstance(parsed_body, dict):
            missing_body_fields = spec_op["json_required_fields"] - set(parsed_body.keys())
            assert not missing_body_fields, f"[{mode}] {op_id} missing required OpenAPI body field(s): {sorted(missing_body_fields)}"
            if spec_op["json_allowed_fields"]:
                unknown_body_fields = set(parsed_body.keys()) - spec_op["json_allowed_fields"]
                assert not unknown_body_fields, f"[{mode}] {op_id} sent unknown OpenAPI body field(s): {sorted(unknown_body_fields)}"

    if "raw" in case:
        assert sent_ct == case["content_type"], f"[{mode}] {op_id} raw content-type mismatch"
        assert rec["content"] == case["raw"], f"[{mode}] {op_id} raw body mismatch"


def _verify_sync(spec_ops: dict[str, dict[str, Any]], cases: list[dict[str, Any]]) -> None:
    recorded, transport = _make_recorder()
    with Leap(api_key="leap_drift_test", http_client=httpx.Client(transport=transport)) as client:
        for case in cases:
            recorded.clear()
            case["call"](client)
            assert len(recorded) == 1, f"[sync] {case['op']} expected 1 request, got {len(recorded)}"
            _assert_wire_match(case, recorded[0], spec_ops[case["op"]], "sync")


async def _verify_async(spec_ops: dict[str, dict[str, Any]], cases: list[dict[str, Any]]) -> None:
    recorded, transport = _make_recorder()
    async with AsyncLeap(api_key="leap_drift_test", http_client=httpx.AsyncClient(transport=transport)) as client:
        for case in cases:
            recorded.clear()
            await case["call"](client)
            assert len(recorded) == 1, f"[async] {case['op']} expected 1 request, got {len(recorded)}"
            _assert_wire_match(case, recorded[0], spec_ops[case["op"]], "async")


def main() -> None:
    check_live = "--live" in sys.argv
    spec = _load_spec(check_live)
    _verify_generated_file(spec)

    spec_ops = _extract_spec_ops(spec)
    covered = set(COVERED_OPERATIONS)
    if covered != set(spec_ops.keys()):
        missing = sorted(set(spec_ops.keys()) - covered)
        extra = sorted(covered - set(spec_ops.keys()))
        raise AssertionError(f"Operation coverage drift: missing={missing}, extra={extra}")

    cases = _wire_cases()
    tested_ops = {c["op"] for c in cases}
    if tested_ops != set(spec_ops.keys()):
        raise AssertionError(f"Wire test cases missing ops: {sorted(set(spec_ops.keys()) - tested_ops)}")

    _verify_sync(spec_ops, cases)
    asyncio.run(_verify_async(spec_ops, cases))
    live_note = " (matched live OpenAPI)" if check_live else ""
    print(
        f"Drift check passed: {len(spec_ops)} OpenAPI operations exact-verified across {len(cases)} calls "
        f"for BOTH Leap (sync) and AsyncLeap (async){live_note}."
    )


if __name__ == "__main__":
    main()
