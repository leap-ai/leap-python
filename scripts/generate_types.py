#!/usr/bin/env python3
"""Deterministically generate src/leap_ai/_generated_types.py from openapi/openapi.json."""

from __future__ import annotations

import json
import keyword
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "openapi" / "openapi.json"
OUT_PATH = ROOT / "src" / "leap_ai" / "_generated_types.py"


def _schema_to_py_type(schema: dict[str, Any], known_schemas: set[str], depth: int = 0) -> str:
    if depth > 6:
        return "Any"
    if "$ref" in schema:
        name = str(schema["$ref"]).rsplit("/", 1)[-1]
        return name if name in known_schemas else "Any"
    if "const" in schema:
        return f"Literal[{schema['const']!r}]"
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        vals = ", ".join(repr(v) for v in schema["enum"])
        return f"Literal[{vals}]"
    for combiner in ("anyOf", "oneOf"):
        if combiner in schema and isinstance(schema[combiner], list):
            parts: list[str] = []
            for sub in schema[combiner]:
                t = _schema_to_py_type(sub, known_schemas, depth + 1)
                if t not in parts:
                    parts.append(t)
            return "Union[" + ", ".join(parts) + "]" if len(parts) > 1 else (parts[0] if parts else "Any")

    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        parts = []
        for item in raw_type:
            t = _schema_to_py_type({**schema, "type": item}, known_schemas, depth + 1)
            if t not in parts:
                parts.append(t)
        return "Union[" + ", ".join(parts) + "]" if len(parts) > 1 else (parts[0] if parts else "Any")

    if raw_type == "null":
        return "None"
    if raw_type == "string":
        return "str"
    if raw_type == "integer":
        return "int"
    if raw_type == "number":
        return "Union[int, float]"
    if raw_type == "boolean":
        return "bool"
    if raw_type == "array":
        items = schema.get("items")
        inner = _schema_to_py_type(items, known_schemas, depth + 1) if isinstance(items, dict) else "Any"
        return f"list[{inner}]"
    if raw_type == "object":
        return "dict[str, Any]"
    return "Any"


def generate_source(spec: dict[str, Any]) -> str:
    operations: dict[str, dict[str, Any]] = {}
    for path_str, path_item in sorted(spec.get("paths", {}).items()):
        if not isinstance(path_item, dict):
            continue
        for method, op in sorted(path_item.items()):
            if not isinstance(op, dict) or "operationId" not in op:
                continue
            op_id = str(op["operationId"])
            # OpenAPI top-level security applies unless operation overrides with security: []
            op_sec = op.get("security")
            auth = False if op_sec == [] else True
            req_body = op.get("requestBody", {})
            content = req_body.get("content", {}) if isinstance(req_body, dict) else {}
            content_types = sorted(content.keys())
            query_params = sorted(
                p["name"]
                for p in op.get("parameters", [])
                if isinstance(p, dict) and p.get("in") == "query" and "name" in p
            )
            operations[op_id] = {
                "method": method.upper(),
                "path": path_str,
                "auth": auth,
                "content_types": content_types,
                "query_params": query_params,
            }

    schemas: dict[str, Any] = spec.get("components", {}).get("schemas", {})
    known_names = set(schemas.keys())

    lines: list[str] = [
        '"""Generated from openapi/openapi.json by scripts/generate_types.py. Do not edit by hand."""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any, Literal, TypedDict, Union",
        "",
        f"OPENAPI_VERSION: str = {spec.get('info', {}).get('version', 'unknown')!r}",
        f"OPENAPI_OPERATION_COUNT: int = {len(operations)}",
        "",
        "OPENAPI_OPERATIONS: dict[str, dict[str, Any]] = {",
    ]

    for op_id, meta in sorted(operations.items()):
        lines.append(f"    {op_id!r}: {meta!r},")
    lines.append("}")
    lines.append("")

    for name in sorted(schemas.keys()):
        schema = schemas[name]
        if not isinstance(schema, dict) or schema.get("type") != "object" or "properties" not in schema:
            py_alias = _schema_to_py_type(schema if isinstance(schema, dict) else {}, known_names)
            lines.append(f"{name} = {py_alias}")
            lines.append("")
            continue

        props: dict[str, Any] = schema.get("properties", {})
        required = set(schema.get("required", []))
        has_invalid_ident = any(not k.isidentifier() or keyword.iskeyword(k) for k in props)

        if has_invalid_ident or not props:
            lines.append(f"{name} = dict[str, Any]")
            lines.append("")
            continue

        # Emit functional/class TypedDict with total=False so optional fields type-check smoothly on Python 3.9+
        lines.append(f"class {name}(TypedDict, total=False):")
        for prop_name, prop_schema in props.items():
            py_t = _schema_to_py_type(prop_schema if isinstance(prop_schema, dict) else {}, known_names)
            req_comment = "  # required" if prop_name in required else ""
            lines.append(f"    {prop_name}: {py_t}{req_comment}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> None:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    source = generate_source(spec)
    OUT_PATH.write_text(source, encoding="utf-8")
    print(f"Generated {OUT_PATH} ({len(spec.get('components', {}).get('schemas', {}))} schemas)")


if __name__ == "__main__":
    main()
