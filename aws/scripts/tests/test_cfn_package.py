"""Packaging (bucket from SSM, sam package per root) and nested template integrity."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

import cfn_package
from fakes import FakeCfn, FakeFactory, FakeRunner, FakeS3, FakeSsm, Output, client_error, completed
from iac_common import ScriptError
from mask import Masker

REAL_CLOUDFORMATION = Path(__file__).resolve().parents[2] / "cloudformation"
BUCKET_NAME = "/addons/org/sam-artifacts/bucket-name"
BUCKET = "bucket-fake-value"
LOGICAL_IDS = ["SecurityStack", "MessagingStack", "DataStack", "AppStack"]
OWNER_ACTION = "owner action: account add-ons"


@pytest.fixture
def aws_root(tmp_path: Path) -> Path:
    root = tmp_path / "aws"
    shutil.copytree(REAL_CLOUDFORMATION, root / "cloudformation")
    return root


@pytest.fixture
def runner_temp(tmp_path: Path) -> Path:
    path = tmp_path / "runner-temp"
    for root in ("foundation", "app"):
        (path / "oecalc-instance-dev" / root / "build").mkdir(parents=True)
        (path / "oecalc-instance-dev" / root / "build" / "template.yaml").write_text(
            "Resources: {}\n", encoding="utf-8"
        )
    return path


@pytest.fixture
def environ(runner_temp: Path) -> dict[str, str]:
    return {"RUNNER_TEMP": str(runner_temp)}


def package(
    aws_root: Path,
    environ: dict[str, str],
    runner: FakeRunner,
    ssm: FakeSsm | None = None,
    out: Output | None = None,
    env: str = "dev",
    root: str = "foundation",
) -> cfn_package.PackageResult:
    sink = out or Output()
    return cfn_package.package(
        env,
        root,
        environ=environ,
        factory=FakeFactory(ssm=ssm or FakeSsm({BUCKET_NAME: BUCKET})),
        runner=runner,
        masker=Masker(sink),
        aws_root=aws_root,
    )


def test_the_bucket_is_masked_before_sam_runs(aws_root: Path, environ: dict[str, str]) -> None:
    out = Output()
    runner = FakeRunner()
    runner.actions.append(lambda command: out.lines.append("RUN"))
    result = package(aws_root, environ, runner, out=out)
    assert out.lines[0] == f"::add-mask::{BUCKET}"
    assert out.lines.index("RUN") > 0
    assert result.bucket == BUCKET
    assert BUCKET not in repr(result)


@pytest.mark.parametrize(("root", "config_env"), [("foundation", "dev"), ("app", "dev-app")])
def test_sam_package_uses_the_prefix_and_the_config_section_of_the_root(
    aws_root: Path, environ: dict[str, str], root: str, config_env: str
) -> None:
    runner = FakeRunner()
    result = package(aws_root, environ, runner, root=root)
    command = runner.commands[0]
    assert command[:2] == ["sam", "package"]
    assert command[command.index("--s3-bucket") + 1] == BUCKET
    assert command[command.index("--s3-prefix") + 1] == "over-engineered-simple-calculator-instance-version/dev"
    assert command[command.index("--config-env") + 1] == config_env
    assert command[command.index("--template-file") + 1].endswith(f"oecalc-instance-dev/{root}/build/template.yaml")
    assert result.packaged_template.name == "packaged.yaml"


def test_the_prod_prefix_names_the_environment(aws_root: Path, runner_temp: Path) -> None:
    for root in ("foundation", "app"):
        (runner_temp / "oecalc-instance-prod" / root / "build").mkdir(parents=True)
        (runner_temp / "oecalc-instance-prod" / root / "build" / "template.yaml").write_text("x: 1\n", encoding="utf-8")
    runner = FakeRunner()
    package(aws_root, {"RUNNER_TEMP": str(runner_temp)}, runner, env="prod")
    assert runner.commands[0][runner.commands[0].index("--s3-prefix") + 1].endswith("/prod")


def test_the_output_path_and_the_bucket_are_never_printed(
    aws_root: Path, environ: dict[str, str], runner_temp: Path
) -> None:
    out = Output()
    package(aws_root, environ, FakeRunner(), out=out)
    assert str(runner_temp) not in out.text
    assert out.text.count(BUCKET) == 1  # only inside the mask command


def test_runner_temp_is_required(aws_root: Path) -> None:
    runner = FakeRunner()
    with pytest.raises(ScriptError, match="RUNNER_TEMP"):
        package(aws_root, {}, runner)
    assert runner.commands == []


def test_a_failing_sam_command_does_not_print_its_output(aws_root: Path, environ: dict[str, str]) -> None:
    runner = FakeRunner()
    runner.results = [completed(1, stderr=f"upload to {BUCKET} failed")]
    out = Output()
    with pytest.raises(ScriptError, match=r"sam package of foundation failed \(exit 1\)") as raised:
        package(aws_root, environ, runner, out=out)
    assert BUCKET not in str(raised.value)
    assert BUCKET not in out.text.replace(f"::add-mask::{BUCKET}", "")


def test_the_built_template_is_required(aws_root: Path, environ: dict[str, str], runner_temp: Path) -> None:
    shutil.rmtree(runner_temp / "oecalc-instance-dev" / "app")
    runner = FakeRunner()
    with pytest.raises(ScriptError, match="build"):
        package(aws_root, environ, runner, root="app")
    assert runner.commands == []


def test_an_unknown_environment_is_refused(aws_root: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match="staging"):
        package(aws_root, environ, FakeRunner(), env="staging")


def test_a_missing_ssm_parameter_is_an_owner_action(aws_root: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match=OWNER_ACTION):
        package(aws_root, environ, FakeRunner(), ssm=FakeSsm())


def test_an_empty_value_is_an_owner_action(aws_root: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match=OWNER_ACTION):
        package(aws_root, environ, FakeRunner(), ssm=FakeSsm({BUCKET_NAME: " "}))


def test_an_ssm_error_carries_the_code_only(aws_root: Path, environ: dict[str, str]) -> None:
    with pytest.raises(ScriptError, match="AccessDenied"):
        package(aws_root, environ, FakeRunner(), ssm=FakeSsm(errors={BUCKET_NAME: "AccessDenied"}))


def test_the_registry_is_required(aws_root: Path, environ: dict[str, str]) -> None:
    path = aws_root / "cloudformation" / "templates" / "stacks.json"
    data = json.loads(path.read_text())
    del data["artifactsBucketParameter"]
    path.write_text(json.dumps(data))
    with pytest.raises(ScriptError, match="artifactsBucketParameter"):
        package(aws_root, environ, FakeRunner())


# -- nested template integrity ---------------------------------------------------------------

REGION = "us-east-2"
PREFIX = "repo-fake/dev"
FAKE_ACCOUNT = "123456789012"
UNIFORM = f"https://{BUCKET}.s3.{REGION}.amazonaws.com/{PREFIX}"


def child_text(logical_id: str) -> str:
    return f"# uploaded {logical_id}\nResources: {{}}\n"


def packaged_root(path: Path, urls: dict[str, str], extra: str = "") -> Path:
    lines = ["AWSTemplateFormatVersion: '2010-09-09'", "Resources:"]
    for logical_id, url in urls.items():
        lines += [
            f"  {logical_id}:",
            "    Type: AWS::CloudFormation::Stack",
            "    Properties:",
            f"      TemplateURL: {url}",
            "      Parameters:",
            "        Role: !GetAtt SomeRole.Arn",
        ]
    lines += ["  SomeRole:", "    Type: AWS::IAM::Role", extra]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class Scene:
    """A packaged root, the objects behind its URLs and the nested change sets of CloudFormation."""

    def __init__(self, tmp_path: Path, ids: list[str]) -> None:
        self.cfn = FakeCfn()
        self.s3 = FakeS3()
        urls = {}
        for logical_id in ids:
            key = f"{PREFIX}/{logical_id.lower()}-hash.template"
            urls[logical_id] = f"{UNIFORM}/{logical_id.lower()}-hash.template"
            self.s3.objects[(BUCKET, key)] = child_text(logical_id).encode("utf-8")
            change_set_id = f"nested-change-set-{logical_id}"
            self.cfn.nested.append((logical_id, change_set_id))
            self.cfn.templates[change_set_id] = child_text(logical_id)
        self.path = packaged_root(tmp_path / "packaged.yaml", urls)

    def verify(self, kind: str = "CREATE", bucket: str | None = BUCKET) -> None:
        cfn_package.verify_nested_integrity(
            self.cfn,
            self.s3,
            stack_name="root-stack",
            change_set_name="root-change-set",
            packaged_template=self.path,
            change_set_type=kind,
            bucket=bucket,
        )


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return Scene(tmp_path, LOGICAL_IDS)


def test_integrity_passes_when_every_uploaded_template_matches(scene: Scene) -> None:
    scene.verify()
    assert scene.cfn.deleted == []
    assert {call["TemplateStage"] for call in scene.cfn.get_template_calls} == {"Original"}
    assert len(scene.cfn.get_template_calls) == 4
    assert len(scene.s3.calls) == 4


def test_a_service_added_trailing_newline_is_not_a_difference(scene: Scene) -> None:
    scene.cfn.templates["nested-change-set-DataStack"] += "\n\n"
    scene.verify()
    assert scene.cfn.deleted == []


def test_a_template_in_another_bucket_is_refused_before_it_is_read(scene: Scene) -> None:
    with pytest.raises(ScriptError, match="not in the artifacts bucket") as raised:
        scene.verify(bucket="another-bucket-fake")
    assert BUCKET not in str(raised.value)
    assert scene.s3.calls == []
    assert len(scene.cfn.deleted) == 1


def test_the_nested_describe_calls_use_only_valid_inputs(scene: Scene) -> None:
    scene.verify()
    assert all("IncludeNestedStacks" not in call for call in scene.cfn.describe_calls)


def test_integrity_follows_the_pages_of_the_change_set(scene: Scene) -> None:
    scene.cfn.pages = 3
    scene.verify()
    assert len(scene.cfn.get_template_calls) == 4


def test_integrity_mismatch_refuses_and_deletes_the_root_change_set(scene: Scene) -> None:
    scene.cfn.templates["nested-change-set-DataStack"] = "# tampered\n"
    with pytest.raises(ScriptError, match="DataStack") as raised:
        scene.verify()
    assert "tampered" not in str(raised.value)
    assert scene.cfn.deleted == [{"StackName": "root-stack", "ChangeSetName": "root-change-set"}]


def test_a_nested_change_set_that_the_package_does_not_declare_is_refused(scene: Scene) -> None:
    scene.cfn.nested.append(("ExtraStack", "nested-change-set-ExtraStack"))
    with pytest.raises(ScriptError, match="ExtraStack"):
        scene.verify()
    assert len(scene.cfn.deleted) == 1


def test_a_template_body_that_is_not_text_is_a_mismatch(scene: Scene) -> None:
    scene.cfn.templates["nested-change-set-AppStack"] = {"Resources": {}}
    with pytest.raises(ScriptError, match="AppStack"):
        scene.verify()
    assert len(scene.cfn.deleted) == 1


def test_the_refusal_stands_even_when_the_delete_fails(scene: Scene) -> None:
    scene.cfn.templates["nested-change-set-AppStack"] = "other"
    scene.cfn.delete_error = "AccessDenied"
    with pytest.raises(ScriptError, match="AppStack") as raised:
        scene.verify()
    assert "AccessDenied" in str(raised.value)


def test_no_nested_change_set_at_all_is_a_failure_not_a_pass(scene: Scene) -> None:
    scene.cfn.nested = []
    with pytest.raises(ScriptError, match="no nested change set"):
        scene.verify("UPDATE")
    assert len(scene.cfn.deleted) == 1


def test_a_create_needs_a_nested_change_set_for_every_declared_stack(scene: Scene) -> None:
    scene.cfn.nested = scene.cfn.nested[:3]
    with pytest.raises(ScriptError, match="AppStack"):
        scene.verify("CREATE")
    assert len(scene.cfn.deleted) == 1


def test_an_update_may_leave_unchanged_nested_stacks_out(scene: Scene) -> None:
    scene.cfn.nested = scene.cfn.nested[-1:]
    scene.verify("UPDATE")
    assert len(scene.s3.calls) == 1


def test_a_stack_change_without_a_nested_change_set_id_is_refused(scene: Scene) -> None:
    class NoId(FakeCfn):
        def describe_change_set(self, **kwargs: Any) -> dict[str, Any]:
            page = super().describe_change_set(**kwargs)
            for change in page["Changes"]:
                change["ResourceChange"].pop("ChangeSetId", None)
                if change["ResourceChange"]["LogicalResourceId"] == "AppStack":
                    change["ResourceChange"]["Action"] = "Add"
            return page

    no_id = NoId()
    no_id.__dict__.update(scene.cfn.__dict__)
    scene.cfn = no_id
    with pytest.raises(ScriptError, match="no nested change set"):
        scene.verify()


def test_a_change_set_without_nested_stacks_has_nothing_to_verify(tmp_path: Path) -> None:
    scene = Scene(tmp_path, [])
    scene.verify("UPDATE")
    assert scene.cfn.get_template_calls == []
    assert scene.s3.calls == []


@pytest.mark.parametrize(
    ("url", "bucket", "key"),
    [
        ("https://my-bucket.s3.us-east-2.amazonaws.com/pre/fix/a.template", "my-bucket", "pre/fix/a.template"),
        ("https://my-bucket.s3.amazonaws.com/pre/a.template", "my-bucket", "pre/a.template"),
        ("https://s3.us-east-2.amazonaws.com/my-bucket/pre/a.template", "my-bucket", "pre/a.template"),
        ("https://s3.amazonaws.com/my-bucket/pre/a b.template", "my-bucket", "pre/a b.template"),
        ("https://s3-us-west-2.amazonaws.com/my-bucket/a.template", "my-bucket", "a.template"),
        ("https://my.dotted.bucket.s3.us-east-2.amazonaws.com/a.template", "my.dotted.bucket", "a.template"),
        ("s3://my-bucket/pre/a.template", "my-bucket", "pre/a.template"),
    ],
)
def test_s3_urls_of_both_styles_are_parsed(url: str, bucket: str, key: str) -> None:
    assert cfn_package.parse_s3_url(url) == (bucket, key)


@pytest.mark.parametrize(
    "url",
    [
        "./nested/app.yaml",
        "https://example.invalid/b/k",
        "https://s3.amazonaws.com/b",
        "https://bkt.s3.evil.example/k",
        "https://s3.evil.example/bkt/k",
        "https://bkt.s3.us-east-2.amazonaws.com.evil.example/k",
        "",
    ],
)
def test_a_url_that_is_not_an_s3_object_is_refused_without_echoing_it(url: str) -> None:
    with pytest.raises(ScriptError) as raised:
        cfn_package.parse_s3_url(url)
    assert url not in str(raised.value) or url == ""


def test_a_local_path_in_the_packaged_root_is_refused(tmp_path: Path) -> None:
    scene = Scene(tmp_path, ["AppStack"])
    scene.path = packaged_root(tmp_path / "local.yaml", {"AppStack": "./nested/app.yaml"})
    with pytest.raises(ScriptError, match="not an S3 URL"):
        scene.verify()


def test_an_unreadable_or_invalid_packaged_template_is_a_named_error(tmp_path: Path) -> None:
    scene = Scene(tmp_path, ["AppStack"])
    scene.path = tmp_path / "missing.yaml"
    with pytest.raises(ScriptError, match="cannot read the template"):
        scene.verify()
    scene.path.write_text("Resources: [unclosed\n", encoding="utf-8")
    with pytest.raises(ScriptError, match="cannot read the template"):
        scene.verify()
    scene.path.write_text("Description: no resources\n", encoding="utf-8")
    with pytest.raises(ScriptError, match="no Resources"):
        scene.verify()


def test_a_stack_without_a_template_url_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("Resources:\n  AppStack:\n    Type: AWS::CloudFormation::Stack\n", encoding="utf-8")
    scene = Scene(tmp_path, ["AppStack"])
    scene.path = path
    with pytest.raises(ScriptError, match="TemplateURL"):
        scene.verify()


def test_an_object_that_cannot_be_read_is_refused_without_bucket_key_or_ids(scene: Scene) -> None:
    scene.s3.error = "AccessDenied"
    with pytest.raises(ScriptError, match="AccessDenied") as raised:
        scene.verify()
    text = str(raised.value)
    assert BUCKET not in text
    assert "hash.template" not in text
    assert FAKE_ACCOUNT not in text
    assert len(scene.cfn.deleted) == 1


def test_a_missing_object_is_refused(scene: Scene) -> None:
    scene.s3.objects.clear()
    with pytest.raises(ScriptError, match="NoSuchKey"):
        scene.verify()


def test_an_oversized_object_is_refused(scene: Scene) -> None:
    key = (BUCKET, f"{PREFIX}/appstack-hash.template")
    scene.s3.objects[key] = b"x" * (cfn_package.MAX_TEMPLATE_BYTES + 1)
    with pytest.raises(ScriptError, match="larger than"):
        scene.verify()


def test_describe_and_get_template_errors_carry_the_code_only(scene: Scene) -> None:
    secret = f"arn:aws:cloudformation:{REGION}:{FAKE_ACCOUNT}:changeSet/x/y"

    def broken(**kwargs: Any) -> dict[str, Any]:
        raise client_error("AccessDenied", secret, "DescribeChangeSet")

    scene.cfn.describe_change_set = broken  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="AccessDenied") as raised:
        scene.verify()
    assert FAKE_ACCOUNT not in str(raised.value)


def test_get_template_error_carries_the_code_only(scene: Scene) -> None:
    def broken(**kwargs: Any) -> dict[str, Any]:
        raise client_error("AccessDenied", f"arn:aws:cloudformation:{REGION}:{FAKE_ACCOUNT}:changeSet/x/y")

    scene.cfn.get_template = broken  # type: ignore[method-assign]
    with pytest.raises(ScriptError, match="AccessDenied") as raised:
        scene.verify()
    assert FAKE_ACCOUNT not in str(raised.value)
