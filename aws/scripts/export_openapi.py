"""Writes the OpenAPI document of the calculator API as YAML (for docs/openapi.yaml at closing).

Usage: python aws/scripts/export_openapi.py <output-path>

The application is built with the in-memory adapters (no AWS call, no environment variable).
The routes and their paths come from the application itself; this script adds what the HTTP
adapter does without declaring it: the bearer scheme on every method except OPTIONS (never on
the health path), the response schemas and the error body. The output is deterministic.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

CORE_SOURCE = Path(__file__).resolve().parents[2] / "core" / "calculator_core" / "src"
BEARER_SCHEME = "bearerAuth"
ERROR_SCHEMA = "ErrorBody"
_PLAIN = re.compile(r"^[A-Za-z_/][A-Za-z0-9_./-]*$")
_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n"})

_STRING = {"type": "string"}
_SCHEMAS: dict[str, dict[str, Any]] = {
    ERROR_SCHEMA: {
        "type": "object",
        "required": ["error"],
        "properties": {
            "error": {
                "type": "object",
                "required": ["code", "message", "request_id"],
                "properties": {"code": _STRING, "message": _STRING, "request_id": _STRING},
            }
        },
    },
    "CalculationRequest": {
        "type": "object",
        "required": ["a", "b"],
        "properties": {"a": _STRING, "b": _STRING},
    },
    "CalculationResult": {
        "type": "object",
        "required": ["calculation_id", "operation", "a", "b", "result", "backend"],
        "properties": {
            name: _STRING for name in ("calculation_id", "operation", "a", "b", "result", "backend")
        },
    },
    "HistoryItem": {
        "type": "object",
        "required": ["calculation_id", "operation", "a", "b", "result", "occurred_at"],
        "properties": {
            name: _STRING
            for name in ("calculation_id", "operation", "a", "b", "result", "occurred_at")
        },
    },
    "HistoryPage": {
        "type": "object",
        "required": ["items", "next_cursor"],
        "properties": {
            "items": {"type": "array", "items": {"$ref": "#/components/schemas/HistoryItem"}},
            "next_cursor": {"type": "string", "nullable": True},
        },
    },
    "HealthStatus": {
        "type": "object",
        "required": ["status"],
        "properties": {"status": {"type": "string", "enum": ["ok", "unavailable"]}},
    },
}
_SCHEMA_BY_PATH_END = {"history": "HistoryPage", "health": "HealthStatus"}


def build_openapi() -> dict[str, Any]:
    """OpenAPI document of the application built with in-memory adapters."""
    sys.path.insert(0, str(CORE_SOURCE))
    from calculator_core.adapters.inbound.http.app import HEALTH_PATH
    from calculator_core.config.container import build_container
    from calculator_core.config.http_app import create_http_app
    from calculator_core.config.settings import Settings

    document: dict[str, Any] = create_http_app(build_container(Settings())).openapi()
    components = document.setdefault("components", {})
    components["securitySchemes"] = {
        BEARER_SCHEME: {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    }
    components["schemas"] = _SCHEMAS
    for path, methods in document["paths"].items():
        for method, operation in methods.items():
            _describe(path, method, operation, path == HEALTH_PATH)
    return document


def _describe(path: str, method: str, operation: dict[str, Any], is_health: bool) -> None:
    if method == "options":
        operation["responses"] = {"200": {"description": "CORS preflight answer."}}
        return
    schema = _SCHEMA_BY_PATH_END.get(path.rsplit("/", 1)[-1], "CalculationResult")
    responses: dict[str, Any] = {"200": _json_response("Success.", schema)}
    if is_health:
        responses["503"] = _json_response("The history worker shows no sign of life.", schema)
    else:
        operation["security"] = [{BEARER_SCHEME: []}]
        for status, text in (
            ("400", "Invalid input."),
            ("401", "Missing or invalid token."),
            ("500", "Internal error."),
        ):
            responses[status] = _json_response(text, ERROR_SCHEMA)
    if method == "post":
        operation["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/CalculationRequest"}}
            },
        }
    operation["responses"] = responses


def _json_response(description: str, schema: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema}"}}},
    }


def to_yaml(value: Any, indent: int = 0) -> str:
    """Minimal deterministic YAML writer for the JSON-like document (insertion order kept)."""
    pad = "  " * indent
    if isinstance(value, dict) and value:
        return "".join(_entry(pad, str(key), item, indent) for key, item in value.items())
    if isinstance(value, list) and value:
        return "".join(_item(pad, item, indent) for item in value)
    return f"{pad}{_scalar(value)}\n"


def _entry(pad: str, key: str, item: Any, indent: int) -> str:
    if _is_block(item):
        return f"{pad}{_scalar(key)}:\n{to_yaml(item, indent + 1)}"
    return f"{pad}{_scalar(key)}: {_scalar(item)}\n"


def _item(pad: str, item: Any, indent: int) -> str:
    if _is_block(item):
        inner = to_yaml(item, indent + 1)
        return f"{pad}-{inner[len(pad) + 1 :]}"
    return f"{pad}- {_scalar(item)}\n"


def _is_block(value: Any) -> bool:
    return bool(value) and isinstance(value, dict | list)


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, list):
        return "[]"
    if isinstance(value, str):
        if _PLAIN.match(value) and value.lower() not in _RESERVED:
            return value
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("Usage: export_openapi.py <output-path>\n")
        return 2
    Path(argv[1]).write_bytes(to_yaml(build_openapi()).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
