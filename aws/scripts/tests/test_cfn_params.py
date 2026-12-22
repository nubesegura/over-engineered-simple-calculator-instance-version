"""Parameters per root: each root gets only the keys it declares, run-time values are masked first."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import cfn_params
from fakes import FakeFactory, FakeSsm, Output
from iac_common import ScriptError
from mask import Masker
from support import FAKE_ACCOUNT, fake_outputs

COGNITO_POOL = "us-east-2_FakePool1"
COGNITO_CLIENT = "fakeclientid0123456789abcd"
EMAIL = "owner-fake@example.org"
WEB_ACL = f"arn:aws:wafv2:us-east-2:{FAKE_ACCOUNT}:regional/webacl/fake/abc"
BUCKET = "fake-artifacts-bucket-0001"
SHA = "ab" * 32
BUNDLE_KEY = "over-engineered-simple-calculator-instance-version/dev/0123abc.tar.gz"
ORIGIN = "https://web.example.org"
VALUES = cfn_params.RunValues(artifacts_bucket=BUCKET, bundle_key=BUNDLE_KEY, bundle_sha256=SHA)


def env_vars(**overrides: str) -> dict[str, str]:
    values = {
        "AWS_REGION": "us-east-2",
        "SUPPORT_EMAIL": EMAIL,
        "ALLOWED_ORIGIN": ORIGIN,
        "COGNITO_USER_POOL_ID": COGNITO_POOL,
        "COGNITO_APP_CLIENT_ID": COGNITO_CLIENT,
    }
    values.update(overrides)
    return values


def assemble(
    aws_tree: Path,
    root: str,
    *,
    env: str = "dev",
    environ: dict[str, str] | None = None,
    out: Output | None = None,
    ssm: FakeSsm | None = None,
    outputs: dict[str, str] | None = None,
    values: cfn_params.RunValues = VALUES,
) -> cfn_params.Assembly:
    return cfn_params.assemble(
        env,
        root,
        environ=env_vars() if environ is None else environ,
        factory=FakeFactory(ssm=ssm or FakeSsm()),
        masker=Masker(out or Output()),
        values=values,
        outputs=fake_outputs() if outputs is None and root == "app" else outputs,
        aws_root=aws_tree,
    )


def declared(aws_tree: Path, root: str) -> set[str]:
    template = {"foundation": "root-foundation.yaml", "app": "root-app.yaml"}[root]
    return set(cfn_params.declared_parameters(aws_tree / "cloudformation" / "templates" / template))


@pytest.mark.parametrize("root", ["foundation", "app"])
@pytest.mark.parametrize("env", ["dev", "prod"])
def test_each_root_receives_only_declared_keys_and_every_required_one(aws_tree: Path, root: str, env: str) -> None:
    result = assemble(aws_tree, root, env=env)
    names = declared(aws_tree, root)
    assert set(result.parameters) <= names
    template = aws_tree / "cloudformation" / "templates" / f"root-{root}.yaml"
    required = {name for name, has_default in cfn_params.declared_parameters(template).items() if not has_default}
    assert required <= set(result.parameters)


def test_the_foundation_gets_its_runtime_values_and_none_of_the_app_ones(aws_tree: Path) -> None:
    result = assemble(aws_tree, "foundation")
    assert result.parameters["SupportEmail"] == EMAIL
    assert result.parameters["ArtifactsBucketName"] == BUCKET
    for name in ("BundleKey", "CognitoUserPoolId", "AllowedOrigin", "WebAclArn", "VpcId"):
        assert name not in result.parameters
    assert result.parameters["EnvType"] == "dev"


def test_the_app_gets_outputs_runtime_values_and_the_certificate_ssm_name(aws_tree: Path) -> None:
    result = assemble(aws_tree, "app")
    assert result.parameters["BundleKey"] == BUNDLE_KEY
    assert result.parameters["BundleSha256"] == SHA
    assert result.parameters["ArtifactsBucketName"] == BUCKET
    assert result.parameters["AllowedOrigin"] == ORIGIN
    assert result.parameters["CognitoUserPoolId"] == COGNITO_POOL
    assert result.parameters["CognitoAppClientId"] == COGNITO_CLIENT
    assert result.parameters["VpcId"] == fake_outputs()["VpcId"]
    assert result.parameters["NatGatewayId"] == "none"
    assert result.parameters["CertificateArn"] == "/oecalc/dev/api-certificate-arn"
    assert result.parameters["WebAclArn"] == ""
    assert "SupportEmail" not in result.parameters


def test_the_tags_come_from_the_parameter_file(aws_tree: Path) -> None:
    result = assemble(aws_tree, "foundation")
    assert result.tags["env-type"] == "dev"
    assert result.tags["repo-name"] == "over-engineered-simple-calculator-instance-version"


def test_run_time_values_are_masked_before_anything_else_and_before_a_refusal(aws_tree: Path) -> None:
    out = Output()
    with pytest.raises(ScriptError, match="COGNITO_APP_CLIENT_ID"):
        assemble(aws_tree, "app", environ=env_vars(COGNITO_APP_CLIENT_ID=""), out=out)
    assert f"::add-mask::{COGNITO_POOL}" in out.lines
    assert f"::add-mask::{EMAIL}" in out.lines
    assert out.lines[0].startswith("::add-mask::")


def test_a_missing_value_names_the_variable_and_never_a_value(aws_tree: Path) -> None:
    with pytest.raises(ScriptError) as raised:
        assemble(aws_tree, "app", environ=env_vars(COGNITO_USER_POOL_ID=" "))
    assert "COGNITO_USER_POOL_ID" in str(raised.value)
    assert COGNITO_CLIENT not in str(raised.value)


def test_the_app_needs_the_foundation_outputs(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="foundation outputs"):
        assemble(aws_tree, "app", outputs={})


def test_the_outputs_handed_to_the_app_are_masked(aws_tree: Path) -> None:
    out = Output()
    assemble(aws_tree, "app", out=out)
    assert f"::add-mask::{fake_outputs()['VpcId']}" in out.lines
    assert f"::add-mask::{fake_outputs()['KeyArn']}" in out.lines


@pytest.mark.parametrize("key", ["", "has space", "a;b"])
def test_a_bad_bundle_key_is_refused(aws_tree: Path, key: str) -> None:
    values = cfn_params.RunValues(BUCKET, key, SHA)
    with pytest.raises(ScriptError, match="bundle key"):
        assemble(aws_tree, "app", values=values)


@pytest.mark.parametrize("digest", ["", "AB" * 32, "ab" * 31])
def test_a_bad_bundle_digest_is_refused(aws_tree: Path, digest: str) -> None:
    values = cfn_params.RunValues(BUCKET, BUNDLE_KEY, digest)
    with pytest.raises(ScriptError, match="SHA-256"):
        assemble(aws_tree, "app", values=values)


def test_the_bucket_is_masked_and_required(aws_tree: Path) -> None:
    out = Output()
    assemble(aws_tree, "app", out=out)
    assert f"::add-mask::{BUCKET}" in out.lines
    with pytest.raises(ScriptError, match="artifacts bucket"):
        assemble(aws_tree, "foundation", values=cfn_params.RunValues())


def test_a_missing_origin_names_the_variable(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="ALLOWED_ORIGIN"):
        assemble(aws_tree, "app", environ=env_vars(ALLOWED_ORIGIN=""))


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_an_empty_support_email_is_refused(aws_tree: Path, env: str) -> None:
    with pytest.raises(ScriptError, match="SUPPORT_EMAIL") as caught:
        assemble(aws_tree, "foundation", env=env, environ=env_vars(SUPPORT_EMAIL="  "))
    assert EMAIL not in str(caught.value)


def test_a_placeholder_support_email_is_refused_without_showing_it(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="SUPPORT_EMAIL is not an e-mail address") as caught:
        assemble(aws_tree, "foundation", environ=env_vars(SUPPORT_EMAIL="REPLACE_ME"))
    assert "REPLACE_ME" not in str(caught.value)


def test_an_unknown_root_is_refused(aws_tree: Path) -> None:
    with pytest.raises(ScriptError, match="unknown root"):
        assemble(aws_tree, "edge")


@pytest.mark.parametrize("region", ["", "us-west-2"])
def test_a_region_that_differs_from_samconfig_is_refused(aws_tree: Path, region: str) -> None:
    with pytest.raises(ScriptError, match="region|AWS_REGION"):
        assemble(aws_tree, "foundation", environ=env_vars(AWS_REGION=region))


def test_tags_must_be_complete_and_match_the_environment(aws_tree: Path) -> None:
    path = aws_tree / "cloudformation" / "parameters" / "dev-us-east-2.json"
    data = json.loads(path.read_text())
    data["Tags"]["env-type"] = "prod"
    path.write_text(json.dumps(data))
    with pytest.raises(ScriptError, match="env-type"):
        assemble(aws_tree, "foundation")
    del data["Tags"]["app-name"]
    path.write_text(json.dumps(data))
    with pytest.raises(ScriptError, match="missing tags: app-name"):
        assemble(aws_tree, "foundation")


def test_a_declared_parameter_without_a_value_is_refused(aws_tree: Path) -> None:
    path = aws_tree / "cloudformation" / "parameters" / "dev-us-east-2.json"
    data = json.loads(path.read_text())
    del data["Parameters"]["VpcCidr"]
    path.write_text(json.dumps(data))
    with pytest.raises(ScriptError, match="VpcCidr"):
        assemble(aws_tree, "foundation")


def set_web_acl_name(aws_tree: Path, env: str, name: str) -> None:
    path = aws_tree / "cloudformation" / "templates" / "stacks.json"
    data = json.loads(path.read_text())
    data["webAclArnParameter"][env] = name
    path.write_text(json.dumps(data))


def test_prod_without_a_web_acl_says_so_and_dev_does_not(aws_tree: Path) -> None:
    prod = assemble(aws_tree, "app", env="prod")
    assert prod.parameters["WebAclArn"] == ""
    assert cfn_params.NO_WAF_SUMMARY in prod.summary
    assert assemble(aws_tree, "app").summary == []


def test_a_web_acl_is_read_and_masked_when_the_registry_names_it(aws_tree: Path) -> None:
    set_web_acl_name(aws_tree, "prod", "/addons/org/waf/arn")
    out = Output()
    result = assemble(aws_tree, "app", env="prod", ssm=FakeSsm({"/addons/org/waf/arn": WEB_ACL}), out=out)
    assert result.parameters["WebAclArn"] == WEB_ACL
    assert out.lines.count(f"::add-mask::{WEB_ACL}") == 1


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_an_unpublished_web_acl_parameter_means_none(aws_tree: Path, env: str) -> None:
    set_web_acl_name(aws_tree, env, "/addons/org/waf/arn")
    result = assemble(aws_tree, "app", env=env, ssm=FakeSsm())
    assert result.parameters["WebAclArn"] == ""
    assert (cfn_params.NO_WAF_SUMMARY in result.summary) == (env == "prod")


def test_a_web_acl_that_is_not_regional_is_refused(aws_tree: Path) -> None:
    set_web_acl_name(aws_tree, "prod", "/addons/org/waf/arn")
    with pytest.raises(ScriptError, match="not a regional web ACL"):
        assemble(aws_tree, "app", env="prod", ssm=FakeSsm({"/addons/org/waf/arn": "arn:aws:wafv2:global"}))


def test_an_ssm_error_for_the_web_acl_carries_the_code_only(aws_tree: Path) -> None:
    set_web_acl_name(aws_tree, "prod", "/addons/org/waf/arn")
    with pytest.raises(ScriptError, match="AccessDenied"):
        assemble(aws_tree, "app", env="prod", ssm=FakeSsm(errors={"/addons/org/waf/arn": "AccessDenied"}))
