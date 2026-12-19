"""Small in-memory stand-ins for the AWS clients and the command runner (no network)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import Any

from botocore.exceptions import ClientError


def client_error(code: str, message: str = "boom", operation: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


def completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeRunner:
    """Records every command; an action may create files or fail the call."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.stdins: list[str | None] = []
        self.results: list[subprocess.CompletedProcess[str]] = []
        self.actions: list[Callable[[list[str]], None]] = []

    def __call__(self, command: list[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        self.stdins.append(stdin)
        for action in self.actions:
            action(command)
        return self.results.pop(0) if self.results else completed()


class FakeSsm:
    """get_parameter over a dict; a name in `errors` raises that error code instead."""

    def __init__(
        self,
        values: dict[str, str] | None = None,
        errors: dict[str, str] | None = None,
        documents: dict[str, str] | None = None,
    ) -> None:
        self.values = values or {}
        self.errors = errors or {}
        self.documents = documents or {}
        self.calls: list[dict[str, Any]] = []

    def get_document(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs["Name"] not in self.documents:
            raise client_error("InvalidDocument", operation="GetDocument")
        return {"Name": kwargs["Name"], "Content": self.documents[kwargs["Name"]]}

    def get_parameter(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        name = kwargs["Name"]
        if name in self.errors:
            raise client_error(self.errors[name], operation="GetParameter")
        if name not in self.values:
            raise client_error("ParameterNotFound", operation="GetParameter")
        return {"Parameter": {"Name": name, "Value": self.values[name]}}


class FakeCfn:
    """CloudFormation change sets: nested change set ids and their original templates."""

    def __init__(self) -> None:
        self.nested: list[tuple[str, str]] = []  # (logical id, nested change set id)
        self.templates: dict[str, Any] = {}  # nested change set id -> TemplateBody
        self.pages: int = 1
        self.deleted: list[dict[str, Any]] = []
        self.get_template_calls: list[dict[str, Any]] = []
        self.delete_error: str | None = None
        self.describe_calls: list[dict[str, Any]] = []

    def _record_describe(self, kwargs: dict[str, Any]) -> None:
        """DescribeChangeSet takes only these inputs; anything else is a ParamValidationError in boto3."""
        unknown = set(kwargs) - {"StackName", "ChangeSetName", "NextToken", "IncludePropertyValues"}
        if unknown:
            raise TypeError(f"unknown DescribeChangeSet parameters: {sorted(unknown)}")
        self.describe_calls.append(kwargs)

    def describe_change_set(self, **kwargs: Any) -> dict[str, Any]:
        self._record_describe(kwargs)
        changes = [
            {
                "Type": "Resource",
                "ResourceChange": {
                    "Action": "Modify",
                    "LogicalResourceId": logical,
                    "ResourceType": "AWS::CloudFormation::Stack",
                    "ChangeSetId": change_set_id,
                },
            }
            for logical, change_set_id in self.nested
        ]
        changes.append(
            {
                "Type": "Resource",
                "ResourceChange": {
                    "Action": "Modify",
                    "LogicalResourceId": "Something",
                    "ResourceType": "AWS::Lambda::Function",
                },
            }
        )
        size = max(1, -(-len(changes) // self.pages))
        token = kwargs.get("NextToken")
        start = int(token) if token else 0
        page: dict[str, Any] = {"Changes": changes[start : start + size]}
        if start + size < len(changes):
            page["NextToken"] = str(start + size)
        return page

    def get_template(self, **kwargs: Any) -> dict[str, Any]:
        self.get_template_calls.append(kwargs)
        return {"TemplateBody": self.templates[kwargs["ChangeSetName"]]}

    def delete_change_set(self, **kwargs: Any) -> dict[str, Any]:
        self.deleted.append(kwargs)
        if self.delete_error:
            raise client_error(self.delete_error, operation="DeleteChangeSet")
        return {}


class _Body:
    """The streaming body of an S3 object."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, amount: int | None = None) -> bytes:
        return self.data if amount is None else self.data[:amount]


class FakeS3:
    """get_object over a dict keyed by (bucket, key); an unknown key raises NoSuchKey."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = objects or {}
        self.calls: list[dict[str, Any]] = []
        self.error: str | None = None

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.error:
            raise client_error(self.error, "arn:aws:s3:::secret-bucket-fake " + "9" * 12, "GetObject")
        key = (kwargs["Bucket"], kwargs["Key"])
        if key not in self.objects:
            raise client_error("NoSuchKey", operation="GetObject")
        return {"Body": _Body(self.objects[key])}


class FakeFactory:
    """Callable (service, region) -> client; remembers which clients were requested."""

    def __init__(self, **clients: Any) -> None:
        self.clients = clients
        self.requested: list[tuple[str, str]] = []

    def __call__(self, service: str, region: str) -> Any:
        self.requested.append((service, region))
        return self.clients[service]


class Output:
    """Collects the lines a script would print."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)
