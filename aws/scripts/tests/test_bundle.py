"""Bundle: the build wrapper checks what the script reports; the upload never overwrites a key with other content."""

from __future__ import annotations

import base64
import hashlib
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

import bundle
from fakes import FakeFactory, FakeRunner, FakeSsm, Output, client_error, completed
from iac_common import ScriptError
from mask import Masker
from support import FAKE_ACCOUNT, REAL_AWS

COMMIT = "0123456789abcdef0123456789abcdef01234567"
KEY = f"over-engineered-simple-calculator-instance-version/dev/{COMMIT}.tar.gz"
BUCKET = "fake-artifacts-bucket-0001"
BUCKET_PARAMETER = "/addons/org/sam-artifacts/bucket-name"
REGION = "us-east-2"
CONTENT = b"fake bundle content"
SHA = hashlib.sha256(CONTENT).hexdigest()
CHECKSUM = base64.b64encode(hashlib.sha256(CONTENT).digest()).decode("ascii")


class FakeS3:
    """head_bucket, put_object (conditional) and head_object over a dict of key -> checksum."""

    def __init__(self, region: str = REGION, existing: dict[str, str] | None = None) -> None:
        self.region = region
        self.objects: dict[str, str] = dict(existing or {})
        self.puts: list[dict[str, Any]] = []
        self.owner_checks: list[str] = []
        self.put_error: str | None = None
        self.bucket_error: str | None = None

    def head_bucket(self, **kwargs: Any) -> dict[str, Any]:
        self.owner_checks.append(kwargs["ExpectedBucketOwner"])
        if self.bucket_error:
            raise client_error(self.bucket_error, operation="HeadBucket")
        return {"BucketRegion": self.region}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        if self.put_error:
            raise client_error(self.put_error, operation="PutObject")
        if kwargs["Key"] in self.objects:
            assert kwargs["IfNoneMatch"] == "*"
            raise client_error("PreconditionFailed", operation="PutObject")
        self.puts.append({**kwargs, "Body": kwargs["Body"].read()})
        self.objects[kwargs["Key"]] = kwargs["ChecksumSHA256"]
        return {}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["ChecksumMode"] == "ENABLED"
        return {"ChecksumSHA256": self.objects[kwargs["Key"]]} if self.objects[kwargs["Key"]] else {}


class FakeSts:
    def get_caller_identity(self) -> dict[str, str]:
        return {"Account": FAKE_ACCOUNT}


def make_file(tmp_path: Path) -> Path:
    path = tmp_path / f"{COMMIT}.tar.gz"
    path.write_bytes(CONTENT)
    return path


def script_output(path: Path, key: str = KEY, sha: str = SHA) -> str:
    return f"BUNDLE_KEY={key}\nBUNDLE_SHA256={sha}\nBUNDLE_FILE={path}\n"


def build(
    aws_tree: Path, runner: FakeRunner, environ: dict[str, str] | None = None, out: Output | None = None
) -> bundle.Bundle:
    return bundle.build("dev", environ=environ or {}, runner=runner, emit=out or Output(), aws_root=aws_tree)


def test_build_runs_the_script_and_returns_the_checked_values(aws_tree: Path, tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    result = build(aws_tree, runner, {"GITHUB_SHA": COMMIT})
    assert runner.commands == [["bash", str(aws_tree / "scripts" / "build_bundle.sh"), "dev", COMMIT]]
    assert (result.key, result.sha256) == (KEY, SHA)


def test_build_without_a_commit_leaves_it_to_the_script(aws_tree: Path, tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    build(aws_tree, runner)
    assert runner.commands[0][-1] == "dev"


def test_a_bad_commit_id_stops_before_the_build(aws_tree: Path) -> None:
    runner = FakeRunner()
    with pytest.raises(ScriptError, match="GITHUB_SHA"):
        build(aws_tree, runner, {"GITHUB_SHA": "main"})
    assert runner.commands == []


def test_a_failed_build_shows_the_redacted_script_error(aws_tree: Path) -> None:
    runner = FakeRunner()
    stderr = f"build_bundle: error: no aarch64 wheel for the pin foo==1.0 in {FAKE_ACCOUNT} arn:aws:s3:::secret-bucket"
    runner.results = [completed(1, stderr=stderr)]
    out = Output()
    with pytest.raises(ScriptError, match=r"build failed \(exit 1\)"):
        build(aws_tree, runner, out=out)
    assert "no aarch64 wheel for the pin foo==1.0" in out.text
    assert FAKE_ACCOUNT not in out.text
    assert "secret-bucket" not in out.text


def test_a_report_with_a_missing_line_is_refused(aws_tree: Path, tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=f"BUNDLE_KEY={KEY}\nBUNDLE_SHA256={SHA}\n")]
    with pytest.raises(ScriptError, match="BUNDLE_FILE"):
        build(aws_tree, runner)


@pytest.mark.parametrize(
    ("key", "sha", "message"),
    [
        (KEY, "XYZ", "malformed"),
        ("other-repository/dev/x.tar.gz", SHA, "outside the repository"),
        (f"over-engineered-simple-calculator-instance-version/prod/{COMMIT}.tar.gz", SHA, "outside the repository"),
        (f"over-engineered-simple-calculator-instance-version/dev/{COMMIT}.zip", SHA, "outside the repository"),
        (KEY, "0" * 64, "does not match"),
    ],
)
def test_a_wrong_report_is_refused(aws_tree: Path, tmp_path: Path, key: str, sha: str, message: str) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path), key, sha))]
    with pytest.raises(ScriptError, match=message):
        build(aws_tree, runner)


def test_a_missing_bundle_file_is_a_named_error(aws_tree: Path, tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(tmp_path / "absent.tar.gz"))]
    with pytest.raises(ScriptError, match="cannot read the bundle file"):
        build(aws_tree, runner)


def test_an_unknown_environment_is_refused(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="unknown environment"):
        bundle.build("qa", environ={}, runner=FakeRunner(), emit=Output(), aws_root=aws_tree)


def upload(tmp_path: Path, s3: FakeS3, out: Output | None = None) -> bool:
    item = bundle.Bundle(KEY, SHA, make_file(tmp_path))
    return bundle.upload(
        item, bucket=BUCKET, region=REGION, account=FAKE_ACCOUNT, factory=FakeFactory(s3=s3), emit=out or Output()
    )


def test_a_new_key_is_uploaded_with_its_checksum_and_a_condition(tmp_path: Path) -> None:
    s3 = FakeS3()
    assert upload(tmp_path, s3) is True
    put = s3.puts[0]
    assert (put["Key"], put["Body"], put["ChecksumSHA256"]) == (KEY, CONTENT, CHECKSUM)
    assert (put["ExpectedBucketOwner"], put["IfNoneMatch"]) == (FAKE_ACCOUNT, "*")
    assert s3.owner_checks == [FAKE_ACCOUNT]


def test_the_same_content_under_the_same_key_is_left_alone(tmp_path: Path) -> None:
    s3 = FakeS3(existing={KEY: CHECKSUM})
    out = Output()
    assert upload(tmp_path, s3, out) is False
    assert s3.puts == []
    assert "same SHA-256" in out.text


def test_other_content_under_the_same_key_is_refused(tmp_path: Path) -> None:
    s3 = FakeS3(existing={KEY: base64.b64encode(b"x" * 32).decode()})
    with pytest.raises(ScriptError, match="never overwritten"):
        upload(tmp_path, s3)
    assert s3.puts == []


def test_an_existing_object_without_a_checksum_cannot_be_compared(tmp_path: Path) -> None:
    with pytest.raises(ScriptError, match="no SHA-256 checksum"):
        upload(tmp_path, FakeS3(existing={KEY: ""}))


def test_a_bucket_in_another_region_is_refused_before_any_put(tmp_path: Path) -> None:
    s3 = FakeS3(region="us-west-2")
    with pytest.raises(ScriptError, match="environment region"):
        upload(tmp_path, s3)
    assert s3.puts == []


@pytest.mark.parametrize("code", ["403", "AccessDenied"])
def test_a_bucket_of_another_account_is_refused_with_the_code_only(tmp_path: Path, code: str) -> None:
    s3 = FakeS3()
    s3.bucket_error = code
    with pytest.raises(ScriptError, match=code) as caught:
        upload(tmp_path, s3)
    assert BUCKET not in str(caught.value)
    assert s3.puts == []


def test_an_upload_error_carries_the_code_only(tmp_path: Path) -> None:
    s3 = FakeS3()
    s3.put_error = "AccessDenied"
    with pytest.raises(ScriptError, match="cannot upload the bundle: AccessDenied"):
        upload(tmp_path, s3)


def test_a_vanished_file_is_a_named_error(tmp_path: Path) -> None:
    item = bundle.Bundle(KEY, SHA, tmp_path / "gone.tar.gz")
    with pytest.raises(ScriptError, match="cannot upload the bundle: FileNotFoundError"):
        bundle.upload(
            item, bucket=BUCKET, region=REGION, account=FAKE_ACCOUNT, factory=FakeFactory(s3=FakeS3()), emit=Output()
        )


def publish(aws_tree: Path, tmp_path: Path, s3: FakeS3, ssm: FakeSsm, out: Output) -> bundle.Bundle:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    return bundle.publish(
        "dev",
        environ={},
        factory=FakeFactory(s3=s3, ssm=ssm, sts=FakeSts()),
        runner=runner,
        masker=Masker(out),
        emit=out,
        aws_root=aws_tree,
    )


def test_publish_masks_the_bucket_and_the_account_before_the_upload(aws_tree: Path, tmp_path: Path) -> None:
    out, s3 = Output(), FakeS3()
    result = publish(aws_tree, tmp_path, s3, FakeSsm({BUCKET_PARAMETER: BUCKET}), out)
    assert result.sha256 == SHA
    assert out.lines.index(f"::add-mask::{BUCKET}") < out.lines.index("Bundle uploaded")
    assert f"::add-mask::{FAKE_ACCOUNT}" in out.lines
    assert [line for line in out.lines if BUCKET in line] == [f"::add-mask::{BUCKET}"]


def test_publish_stops_when_the_bucket_parameter_is_missing(aws_tree: Path, tmp_path: Path) -> None:
    s3 = FakeS3()
    with pytest.raises(ScriptError, match="owner action: account add-ons"):
        publish(aws_tree, tmp_path, s3, FakeSsm(), Output())
    assert s3.puts == []


def test_publish_stops_when_the_caller_account_is_unknown(aws_tree: Path, tmp_path: Path) -> None:
    class DeniedSts:
        def get_caller_identity(self) -> dict[str, str]:
            raise client_error("AccessDenied", operation="GetCallerIdentity")

    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    with pytest.raises(ScriptError, match="cannot read the caller account: AccessDenied"):
        bundle.publish(
            "dev",
            environ={},
            factory=FakeFactory(s3=FakeS3(), ssm=FakeSsm({BUCKET_PARAMETER: BUCKET}), sts=DeniedSts()),
            runner=runner,
            masker=Masker(Output()),
            emit=Output(),
            aws_root=aws_tree,
        )


@mock_aws
def test_the_upload_arguments_are_accepted_by_the_s3_api(tmp_path: Path) -> None:
    """Shape check of head_bucket and put_object (owner, region, checksum, condition) against the S3 emulation.

    The emulation does not return the checksum on HEAD, so the comparison of an existing key is covered by FakeS3.
    """
    client = boto3.client("s3", region_name=REGION)
    client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
    account = boto3.client("sts", region_name=REGION).get_caller_identity()["Account"]
    item = bundle.Bundle(KEY, SHA, make_file(tmp_path))
    uploaded = bundle.upload(
        item, bucket=BUCKET, region=REGION, account=account, factory=FakeFactory(s3=client), emit=Output()
    )
    assert uploaded is True
    assert client.get_object(Bucket=BUCKET, Key=KEY)["Body"].read() == CONTENT


def test_main_build_and_publish_exit_codes(aws_tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeRunner()
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    assert bundle.main(["build", "--env", "dev"], environ={}, runner=runner, aws_root=aws_tree) == 0
    assert bundle.main(["build", "--env", "qa"], environ={}, runner=FakeRunner(), aws_root=aws_tree) == 1
    assert "bundle refused" in capsys.readouterr().err
    runner.results = [completed(0, stdout=script_output(make_file(tmp_path)))]
    factory = FakeFactory(s3=FakeS3(), ssm=FakeSsm({BUCKET_PARAMETER: BUCKET}), sts=FakeSts())
    assert bundle.main(["publish", "--env", "dev"], environ={}, runner=runner, factory=factory, aws_root=aws_tree) == 0


def test_main_hides_an_unexpected_error(aws_tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def broken(command: list[str], *, stdin: str | None = None) -> None:
        raise RuntimeError(f"detail {FAKE_ACCOUNT}")

    assert bundle.main(["build", "--env", "dev"], environ={}, runner=broken, aws_root=aws_tree) == 1  # type: ignore[arg-type]
    assert FAKE_ACCOUNT not in capsys.readouterr().err


# build_bundle.sh itself: run offline with a stub pip, so no network and no aarch64 interpreter are needed.

SCRIPT = REAL_AWS / "scripts" / "build_bundle.sh"


def run_script(tmp_path: Path, pip_stderr: str, pip_exit: int) -> subprocess.CompletedProcess[str]:
    """Run the real script against a copy of the repository layout, a cached fake interpreter and a stub pip."""
    repo = tmp_path / "repo"
    (repo / "aws" / "scripts").mkdir(parents=True)
    (repo / "aws" / "src").mkdir()
    shutil.copy(SCRIPT, repo / "aws" / "scripts" / "build_bundle.sh")
    (repo / "aws" / "src" / "requirements.txt").write_text("fakepkg==1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
    stub = tmp_path / "stub-python"
    stub.write_text(
        f'#!/usr/bin/env bash\n[[ "$3" == "download" ]] || exit 0\necho "{pip_stderr}" >&2\nexit {pip_exit}\n'
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return subprocess.run(  # noqa: S603
        ["bash", str(repo / "aws" / "scripts" / "build_bundle.sh"), "dev", COMMIT],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={
            "PATH": "/usr/bin:/bin",
            "BUNDLE_PYTHON": str(stub),
            "SOURCE_DATE_EPOCH": "1",
            "BUNDLE_OUTPUT_DIR": str(tmp_path / "out"),
            "BUNDLE_WORK_DIR": str(tmp_path),
            "BUNDLE_CACHE_DIR": str(tmp_path / "cache"),
        },
    )


@pytest.mark.parametrize(
    ("pip_message", "expected"),
    [
        (
            "ERROR: Could not find a version that satisfies the requirement fakepkg==1.0 (from versions: none)",
            "no aarch64 wheel for CPython 3.14 (manylinux_2_28 or older) for the pin fakepkg==1.0",
        ),
        ("ERROR: No matching distribution found for fakepkg==1.0", "for the pin fakepkg==1.0"),
        (
            "ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE",
            "does not match its pinned SHA-256",
        ),
        ("ERROR: something else broke", "pip download failed"),
    ],
)
def test_the_script_fails_on_a_pin_without_an_aarch64_wheel(tmp_path: Path, pip_message: str, expected: str) -> None:
    result = run_script(tmp_path, pip_message, 1)
    assert result.returncode == 1
    assert expected in result.stderr
    assert "BUNDLE_KEY" not in result.stdout
    assert not (tmp_path / "out" / f"{COMMIT}.tar.gz").exists()


def test_the_script_refuses_a_bad_environment_and_a_bad_commit(tmp_path: Path) -> None:
    for arguments in (["staging"], ["dev", "main"]):
        result = subprocess.run(  # noqa: S603
            ["bash", str(SCRIPT), *arguments],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env={"PATH": "/usr/bin:/bin"},
        )
        assert result.returncode == 1
        assert "usage" in result.stderr or "40 lowercase" in result.stderr
