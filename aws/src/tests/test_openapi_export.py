"""OpenAPI export script (task 7.2, Requirement 13.2)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_openapi.py"
PREFIXES = ("/api/instance/v1", "/api/v1")
OPERATIONS = ("add", "sub", "mul", "div")
HEALTH = "/api/instance/v1/health"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_document_has_the_paths_of_both_prefixes(script: ModuleType) -> None:
    paths = script.build_openapi()["paths"]

    for prefix in PREFIXES:
        for name in (*OPERATIONS, "history"):
            assert f"{prefix}/{name}" in paths
    assert HEALTH in paths
    assert "/api/v1/health" not in paths


def test_bearer_scheme_on_every_method_except_options_and_the_health_path(
    script: ModuleType,
) -> None:
    document = script.build_openapi()

    assert document["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    for path, methods in document["paths"].items():
        for method, operation in methods.items():
            if method == "options" or path == HEALTH:
                assert "security" not in operation, (path, method)
            else:
                assert operation["security"] == [{"bearerAuth": []}], (path, method)


def test_error_body_schema_is_declared_and_used(script: ModuleType) -> None:
    document = script.build_openapi()

    error = document["components"]["schemas"]["ErrorBody"]["properties"]["error"]
    assert set(error["required"]) == {"code", "message", "request_id"}
    add = document["paths"]["/api/v1/add"]["post"]["responses"]
    for status in ("400", "401", "500"):
        schema = add[status]["content"]["application/json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/ErrorBody"}


def test_export_writes_yaml_and_is_deterministic(script: ModuleType, tmp_path: Path) -> None:
    first, second = tmp_path / "first.yaml", tmp_path / "second.yaml"

    assert script.main(["export_openapi.py", str(first)]) == 0
    assert script.main(["export_openapi.py", str(second)]) == 0

    text = first.read_text(encoding="utf-8")
    assert first.read_bytes() == second.read_bytes()
    assert b"\r" not in first.read_bytes()
    assert text.startswith("openapi: ")
    for prefix in PREFIXES:
        assert f"  {prefix}/add:\n" in text
    assert "    bearerAuth:\n" in text
    assert "ErrorBody:\n" in text


def test_the_yaml_writer_handles_nested_values(script: ModuleType) -> None:
    value = {"a": [{"b": 1, "c": [True, None]}, "x y"], "200": {}, "d": "true"}

    assert script.to_yaml(value) == (
        'a:\n  - b: 1\n    c:\n      - true\n      - null\n  - "x y"\n"200": {}\nd: "true"\n'
    )


def test_missing_output_path_is_a_usage_error(script: ModuleType) -> None:
    assert script.main(["export_openapi.py"]) == 2
