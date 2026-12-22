"""Template tests of the CloudFormation layout (spec 004, T1.3; requirements R1-R4, R15).

Offline: parse the templates, the registry and the parameter files with PyYAML and compare them with each other
and with a frozen copy of the resources of the three templates at commit dd7379c.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

CFN = Path(__file__).resolve().parents[2] / "cloudformation"
TEMPLATES = CFN / "templates"
NESTED = TEMPLATES / "nested"
BASELINE_COMMIT = "dd7379c"
GIT = shutil.which("git") or "git"


class CfnLoader(yaml.SafeLoader):
    """SafeLoader that keeps CloudFormation short-form tags (!Ref, !Sub...) as the long form ({"Ref": x})."""


def _short_form(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    value: Any
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        assert isinstance(node, yaml.MappingNode)
        value = loader.construct_mapping(node, deep=True)
    return {suffix if suffix == "Ref" else f"Fn::{suffix}": value}


CfnLoader.add_multi_constructor("!", _short_form)


def load_yaml(text: str) -> dict[str, Any]:
    """Parse CloudFormation YAML with the safe loader subclass (no arbitrary object construction)."""
    loaded: dict[str, Any] = yaml.load(text, Loader=CfnLoader)  # noqa: S506 - CfnLoader subclasses SafeLoader
    return loaded


def load_template(path: Path) -> dict[str, Any]:
    return load_yaml(path.read_text(encoding="utf-8"))


def parse_frozen(block: str) -> dict[str, str]:
    return dict(line.split() for line in block.strip().splitlines())


# Resources of templates/{network,data,app}.yaml at dd7379c (logical id -> type), frozen on purpose.
FROZEN = {
    "network": """
        Vpc AWS::EC2::VPC
        PublicSubnetA AWS::EC2::Subnet
        PublicSubnetB AWS::EC2::Subnet
        PrivateSubnetA AWS::EC2::Subnet
        PrivateSubnetB AWS::EC2::Subnet
        InternetGateway AWS::EC2::InternetGateway
        InternetGatewayAttachment AWS::EC2::VPCGatewayAttachment
        PublicRouteTable AWS::EC2::RouteTable
        PublicDefaultRoute AWS::EC2::Route
        PublicSubnetARouteTableAssociation AWS::EC2::SubnetRouteTableAssociation
        PublicSubnetBRouteTableAssociation AWS::EC2::SubnetRouteTableAssociation
        PrivateRouteTable AWS::EC2::RouteTable
        PrivateSubnetARouteTableAssociation AWS::EC2::SubnetRouteTableAssociation
        PrivateSubnetBRouteTableAssociation AWS::EC2::SubnetRouteTableAssociation
        S3Endpoint AWS::EC2::VPCEndpoint
        DynamoDbEndpoint AWS::EC2::VPCEndpoint
        NatEip AWS::EC2::EIP
        NatGateway AWS::EC2::NatGateway
        NatDefaultRoute AWS::EC2::Route
        FlowLogGroup AWS::Logs::LogGroup
        FlowLogRole AWS::IAM::Role
        FlowLog AWS::EC2::FlowLog
        SwitchLogGroup AWS::Logs::LogGroup
        SwitchDlq AWS::SQS::Queue
        SwitchDlqPolicy AWS::SQS::QueuePolicy
        SwitchRole AWS::IAM::Role
        SwitchFunction AWS::Serverless::Function
        SchedulerRole AWS::IAM::Role
        NatSwitchCustomResource Custom::NatSwitch
        NatOnSchedule AWS::Scheduler::Schedule
        NatCheckSchedule AWS::Scheduler::Schedule
        NatOffSchedule AWS::Scheduler::Schedule
    """,
    "data": """
        KeyProd AWS::KMS::Key
        KeyDev AWS::KMS::Key
        KeyAlias AWS::KMS::Alias
        HistoryTable AWS::DynamoDB::Table
        BackupRole AWS::IAM::Role
        BackupVault AWS::Backup::BackupVault
        BackupPlan AWS::Backup::BackupPlan
        BackupSelection AWS::Backup::BackupSelection
        EventBus AWS::Events::EventBus
        EventBusPolicy AWS::Events::EventBusPolicy
        EventArchive AWS::Events::Archive
        CalculationPerformedRule AWS::Events::Rule
        InternalErrorsRule AWS::Events::Rule
        BackupJobFailedRule AWS::Events::Rule
        HistoryDlq AWS::SQS::Queue
        EventsDlq AWS::SQS::Queue
        HistoryQueue AWS::SQS::Queue
        HistoryQueuePolicy AWS::SQS::QueuePolicy
        HistoryDlqPolicy AWS::SQS::QueuePolicy
        EventsDlqPolicy AWS::SQS::QueuePolicy
        AlertsTopic AWS::SNS::Topic
        AlertsTopicPolicy AWS::SNS::TopicPolicy
    """,
    "app": """
        AlbSecurityGroup AWS::EC2::SecurityGroup
        InstanceSecurityGroup AWS::EC2::SecurityGroup
        InstanceFromAlbIngress AWS::EC2::SecurityGroupIngress
        InstanceRole AWS::IAM::Role
        InstanceProfile AWS::IAM::InstanceProfile
        ApiLogGroup AWS::Logs::LogGroup
        WorkerLogGroup AWS::Logs::LogGroup
        SystemLogGroup AWS::Logs::LogGroup
        SessionLogGroup AWS::Logs::LogGroup
        SessionDocument AWS::SSM::Document
        WorkerFailedMetricFilter AWS::Logs::MetricFilter
        WorkerAliveMetricFilter AWS::Logs::MetricFilter
        NotifierFailedMetricFilter AWS::Logs::MetricFilter
        LaunchTemplate AWS::EC2::LaunchTemplate
        AutoScalingGroup AWS::AutoScaling::AutoScalingGroup
        DrainLifecycleHook AWS::AutoScaling::LifecycleHook
        RequestsPerTargetPolicy AWS::AutoScaling::ScalingPolicy
        CpuTargetPolicy AWS::AutoScaling::ScalingPolicy
        LoadBalancer AWS::ElasticLoadBalancingV2::LoadBalancer
        TargetGroup AWS::ElasticLoadBalancingV2::TargetGroup
        HttpsListener AWS::ElasticLoadBalancingV2::Listener
        WebAclAssociation AWS::WAFv2::WebACLAssociation
        ApiDnsNameParameter AWS::SSM::Parameter
        ApiHostedZoneIdParameter AWS::SSM::Parameter
        AlarmUnhealthyHosts AWS::CloudWatch::Alarm
        AlarmHealthyBelowMin AWS::CloudWatch::Alarm
        AlarmTarget5xx AWS::CloudWatch::Alarm
        AlarmElb5xx AWS::CloudWatch::Alarm
        AlarmHistoryDlq AWS::CloudWatch::Alarm
        AlarmEventsDlq AWS::CloudWatch::Alarm
        AlarmQueueAge AWS::CloudWatch::Alarm
        AlarmWorkerFailed AWS::CloudWatch::Alarm
        AlarmWorkerHeartbeat AWS::CloudWatch::Alarm
        AlarmNotifierFailed AWS::CloudWatch::Alarm
        AlarmTableThrottle AWS::CloudWatch::Alarm
        AlarmAtMax AWS::CloudWatch::Alarm
        AlarmLogsSilent AWS::CloudWatch::Alarm
        AlarmCreditsLow AWS::CloudWatch::Alarm
        AlarmNatPortAllocation AWS::CloudWatch::Alarm
        AlarmNatPacketsDrop AWS::CloudWatch::Alarm
        AlarmNatSwitchErrors AWS::CloudWatch::Alarm
        AlarmNatSwitchDlq AWS::CloudWatch::Alarm
        NightMuteRule AWS::CloudWatch::AlarmMuteRule
        LaunchFailedRule AWS::Events::Rule
        DeployFailedRule AWS::Events::Rule
    """,
}
FROZEN_RESOURCES = {name: parse_frozen(block) for name, block in FROZEN.items()}

NESTED_NAMES = sorted(FROZEN_RESOURCES)
# Resources a root holds besides its nested stacks: the NoEcho address must not cross a nested stack boundary.
ROOT_OWN_RESOURCES = {
    "root-foundation": {"AlertsEmailSubscription": "AWS::SNS::Subscription"},
    "root-app": {},
}
ROOT_FILES = {"foundation": "root-foundation.yaml", "app": "root-app.yaml"}
ALL_TEMPLATES = {f"nested/{n}": NESTED / f"{n}.yaml" for n in NESTED_NAMES}
ALL_TEMPLATES.update({f"root-{k}": TEMPLATES / v for k, v in ROOT_FILES.items()})

MANDATORY_TAGS = {"team-owner", "project-name", "app-name", "repo-name", "env-type"}

# R4: nothing of the shared layer is created here. WebACLAssociation is allowed (it only associates).
FORBIDDEN_PREFIXES = (
    "AWS::CertificateManager::",
    "AWS::Route53::",
    "AWS::Route53Resolver::",
    "AWS::Budgets::",
    "AWS::Cognito::",
    "AWS::WAF::",
    "AWS::WAFRegional::",
)
FORBIDDEN_WAF_TYPES = {
    "AWS::WAFv2::WebACL",
    "AWS::WAFv2::RuleGroup",
    "AWS::WAFv2::IPSet",
    "AWS::WAFv2::RegexPatternSet",
}

# Types that carry no tags by API (or are children of a tagged resource).
UNTAGGABLE_OK = {
    "AWS::EC2::VPCGatewayAttachment",
    "AWS::EC2::Route",
    "AWS::EC2::SubnetRouteTableAssociation",
    "AWS::EC2::SecurityGroupIngress",
    "AWS::SQS::QueuePolicy",
    "AWS::SNS::TopicPolicy",
    "AWS::SNS::Subscription",
    "AWS::KMS::Alias",
    "AWS::Backup::BackupSelection",
    "AWS::Events::EventBusPolicy",
    "AWS::Events::Archive",
    "AWS::IAM::InstanceProfile",
    "AWS::Logs::MetricFilter",
    "AWS::AutoScaling::LifecycleHook",
    "AWS::AutoScaling::ScalingPolicy",
    "AWS::ElasticLoadBalancingV2::Listener",
    "AWS::WAFv2::WebACLAssociation",
    "AWS::Scheduler::Schedule",
    "Custom::NatSwitch",
    "AWS::CloudFormation::Stack",
}


@pytest.fixture(scope="module")
def templates() -> dict[str, dict[str, Any]]:
    return {key: load_template(path) for key, path in ALL_TEMPLATES.items()}


@pytest.fixture(scope="module")
def registry() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((TEMPLATES / "stacks.json").read_text(encoding="utf-8"))
    return loaded


@pytest.fixture(scope="module")
def param_files(registry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        env: json.loads((CFN / spec["parameters"]).read_text(encoding="utf-8"))
        for env, spec in registry["environments"].items()
    }


def tag_sets(resource: dict[str, Any]) -> list[tuple[str, set[str], Any]]:
    """Every tag collection of a resource as (property path, keys, raw tags)."""
    props = resource.get("Properties", {}) or {}
    found: list[tuple[str, set[str], Any]] = []

    def keys_of(tags: Any) -> set[str]:
        if isinstance(tags, dict):
            return set(tags)
        return {t["Key"] for t in tags if isinstance(t, dict) and "Key" in t}

    def walk(node: Any, path: Any) -> Any:
        if isinstance(node, dict):
            for k, v in node.items():
                if k.endswith("Tags") and isinstance(v, (list, dict)):
                    found.append((f"{path}{k}", keys_of(v), v))
                elif k == "TagSpecifications":
                    for i, spec in enumerate(v):
                        found.append((f"{path}{k}[{i}]", keys_of(spec["Tags"]), spec["Tags"]))
                else:
                    walk(v, f"{path}{k}.")

    walk(props, "")
    return found


def tag_value(tags: Any, key: Any) -> Any:
    if isinstance(tags, dict):
        return tags.get(key)
    return next(t["Value"] for t in tags if t.get("Key") == key)


# ---------------------------------------------------------------------------------------------------------
# R3: parity with dd7379c
# ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", NESTED_NAMES)
def test_nested_resources_keep_logical_ids_and_types(templates: Any, name: Any) -> None:
    actual = {k: v["Type"] for k, v in templates[f"nested/{name}"]["Resources"].items()}
    assert actual == FROZEN_RESOURCES[name]


def test_every_old_resource_lives_in_exactly_one_nested_template(templates: Any) -> None:
    owners: dict[str, list[str]] = {}
    for name in NESTED_NAMES:
        for rid in templates[f"nested/{name}"]["Resources"]:
            owners.setdefault(rid, []).append(name)
    expected = {rid for block in FROZEN_RESOURCES.values() for rid in block}
    assert set(owners) == expected
    assert {rid: o for rid, o in owners.items() if len(o) != 1} == {}


def test_frozen_counts_match_the_verified_facts() -> None:
    assert {n: len(r) for n, r in FROZEN_RESOURCES.items()} == {"network": 32, "data": 22, "app": 45}


def test_frozen_list_matches_git_baseline() -> None:
    """Guard the frozen copy itself when the baseline commit is reachable (skipped on shallow clones)."""
    repo = CFN.parents[1]
    actual = {}
    for name in NESTED_NAMES:
        proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell, constant commit id
            [GIT, "-C", str(repo), "show", f"{BASELINE_COMMIT}:aws/cloudformation/templates/{name}.yaml"],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            pytest.skip(f"commit {BASELINE_COMMIT} not available")
        old = load_yaml(proc.stdout.decode("utf-8"))
        actual[name] = {k: v["Type"] for k, v in old["Resources"].items()}
    added = {"SessionLogGroup", "SessionDocument"}  # added after the baseline (session logging owned here)
    # Removed after the baseline: the own log buckets (the shared add-ons bucket is used instead).
    removed = {"AlbLogsBucket", "AlbLogsBucketPolicy", "ServerLogsBucket", "ServerLogsBucketPolicy"}
    del actual["data"]["AlertsEmailSubscription"]  # moved to the foundation root
    actual["app"] = {k: t for k, t in actual["app"].items() if k not in removed}
    assert actual == {n: {k: t for k, t in r.items() if k not in added} for n, r in FROZEN_RESOURCES.items()}


def nested_stacks(root: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in root["Resources"].items() if v["Type"] == "AWS::CloudFormation::Stack"}


def test_roots_hold_nested_stacks_and_the_listed_resources_only(templates: Any) -> None:
    for key, expected in ROOT_OWN_RESOURCES.items():
        stacks = nested_stacks(templates[key])
        own = {k: v["Type"] for k, v in templates[key]["Resources"].items() if k not in stacks}
        assert own == expected, key


def test_no_noecho_parameter_in_a_nested_template(templates: Any) -> None:
    hidden = [
        (n, p) for n in NESTED_NAMES for p, s in templates[f"nested/{n}"]["Parameters"].items() if s.get("NoEcho")
    ]
    assert hidden == []


# ---------------------------------------------------------------------------------------------------------
# R2 / R4: forbidden constructs
# ---------------------------------------------------------------------------------------------------------
def forbidden_types(resources: dict[str, Any]) -> list[str]:
    return sorted(
        f"{rid}={r['Type']}"
        for rid, r in resources.items()
        if r["Type"].startswith(FORBIDDEN_PREFIXES) or r["Type"] in FORBIDDEN_WAF_TYPES
    )


@pytest.mark.parametrize("key", sorted(ALL_TEMPLATES))
def test_no_certificate_dns_web_acl_budget_or_cognito_resource(templates: Any, key: Any) -> None:
    assert forbidden_types(templates[key]["Resources"]) == []


def test_forbidden_type_detector_flags_each_family() -> None:
    sample = {
        f"R{i}": {"Type": t}
        for i, t in enumerate(
            [
                "AWS::CertificateManager::Certificate",
                "AWS::Route53::RecordSet",
                "AWS::WAFv2::WebACL",
                "AWS::Budgets::Budget",
                "AWS::Cognito::UserPool",
                "AWS::WAFv2::WebACLAssociation",
            ]
        )
    }
    assert forbidden_types(sample) == [
        "R0=AWS::CertificateManager::Certificate",
        "R1=AWS::Route53::RecordSet",
        "R2=AWS::WAFv2::WebACL",
        "R3=AWS::Budgets::Budget",
        "R4=AWS::Cognito::UserPool",
    ]


def test_web_acl_is_only_associated_and_only_when_a_arn_is_given(templates: Any) -> None:
    app = templates["nested/app"]
    assoc = app["Resources"]["WebAclAssociation"]
    assert assoc["Type"] == "AWS::WAFv2::WebACLAssociation"
    assert assoc["Condition"] in app["Conditions"]
    assert app["Parameters"]["WebAclArn"]["Default"] == ""


@pytest.mark.parametrize("key", sorted(ALL_TEMPLATES))
def test_no_export_and_no_import_value(key: Any) -> None:
    text = ALL_TEMPLATES[key].read_text(encoding="utf-8")
    assert re.findall(r"Export:|ImportValue", text) == []


def test_app_publishes_the_api_contract_parameters(templates: Any) -> None:
    res = templates["nested/app"]["Resources"]
    names = {k: res[k]["Properties"]["Name"] for k in ("ApiDnsNameParameter", "ApiHostedZoneIdParameter")}
    rendered = {k: v["Fn::Sub"] for k, v in names.items()}
    assert rendered == {
        "ApiDnsNameParameter": "/oecalc/${EnvType}/api-backends/instance/dns-name",
        "ApiHostedZoneIdParameter": "/oecalc/${EnvType}/api-backends/instance/hosted-zone-id",
    }


def test_session_document_logs_to_the_session_log_group(templates: Any) -> None:
    doc = templates["nested/app"]["Resources"]["SessionDocument"]["Properties"]
    inputs = doc["Content"]["inputs"]
    assert (doc["DocumentType"], inputs["cloudWatchLogGroupName"]) == ("Session", {"Ref": "SessionLogGroup"})


# ---------------------------------------------------------------------------------------------------------
# Tags and env-type
# ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", NESTED_NAMES)
def test_every_tag_collection_has_the_mandatory_tags_and_env_type_ref(templates: Any, name: Any) -> None:
    problems = []
    for rid, resource in templates[f"nested/{name}"]["Resources"].items():
        for path, keys, raw in tag_sets(resource):
            missing = MANDATORY_TAGS - keys
            if missing:
                problems.append(f"{rid}.{path} missing {sorted(missing)}")
            elif tag_value(raw, "env-type") not in ({"Ref": "EnvType"}, {"Fn::Ref": "EnvType"}):
                problems.append(f"{rid}.{path} env-type is {tag_value(raw, 'env-type')!r}")
    assert problems == []


@pytest.mark.parametrize("name", NESTED_NAMES)
def test_taggable_resources_are_tagged(templates: Any, name: Any) -> None:
    untagged = sorted(
        f"{rid}:{r['Type']}"
        for rid, r in templates[f"nested/{name}"]["Resources"].items()
        if r["Type"] not in UNTAGGABLE_OK and not tag_sets(r)
    )
    assert untagged == []


def test_static_tag_values_match_the_parameter_files(templates: Any, param_files: Any) -> None:
    """The literal tag values of the templates equal the Tags block of both parameter files (same repository)."""
    for env, pf in param_files.items():
        static = {k: v for k, v in pf["Tags"].items() if k != "env-type"}
        for name in NESTED_NAMES:
            for rid, resource in templates[f"nested/{name}"]["Resources"].items():
                for path, _keys, raw in tag_sets(resource):
                    for key, value in static.items():
                        assert tag_value(raw, key) == value, (env, name, rid, path, key)


def test_parameter_files_carry_the_mandatory_tags_and_their_own_env_type(param_files: Any) -> None:
    for env, pf in param_files.items():
        assert set(pf["Tags"]) == MANDATORY_TAGS
        assert pf["Tags"]["env-type"] == env
        assert pf["Parameters"]["EnvType"] == env


def test_tag_checker_detects_a_missing_env_type() -> None:
    resource = {"Properties": {"Tags": [{"Key": k, "Value": "x"} for k in MANDATORY_TAGS - {"env-type"}]}}
    [(path, keys, _raw)] = tag_sets(resource)
    assert (path, MANDATORY_TAGS - keys) == ("Tags", {"env-type"})


# ---------------------------------------------------------------------------------------------------------
# R1: layout
# ---------------------------------------------------------------------------------------------------------
def test_layout_has_roots_nested_registry_and_parameter_files_only() -> None:
    assert sorted(p.name for p in TEMPLATES.iterdir() if p.is_file() and p.suffix in (".yaml", ".yml")) == [
        "root-app.yaml",
        "root-foundation.yaml",
    ]
    assert sorted(p.name for p in NESTED.iterdir()) == ["app.yaml", "data.yaml", "network.yaml"]
    assert sorted(p.name for p in (CFN / "parameters").iterdir()) == ["dev-us-east-2.json", "prod-us-east-2.json"]


def test_samconfig_has_no_deploy_section() -> None:
    config = tomllib.loads((CFN / "samconfig.toml").read_text(encoding="utf-8"))
    commands = {cmd for section in config.values() if isinstance(section, dict) for cmd in section}
    assert commands == {"global", "build", "validate", "package"}


# ---------------------------------------------------------------------------------------------------------
# Registry vs roots vs parameter files
# ---------------------------------------------------------------------------------------------------------
def test_registry_roots_and_nested_templates_exist_on_disk(registry: Any) -> None:
    for root_name, root in registry["roots"].items():
        assert (CFN / root["template"]).is_file(), root_name
        for nested in root["nestedStacks"]:
            assert (CFN / nested["template"]).is_file(), nested["logicalId"]


@pytest.mark.parametrize("root_name,key", [("foundation", "root-foundation"), ("app", "root-app")])
def test_registry_nested_stacks_match_root_template_in_order(
    registry: Any, templates: Any, root_name: Any, key: Any
) -> None:
    root_reg = registry["roots"][root_name]
    stacks = nested_stacks(templates[key])
    assert [n["logicalId"] for n in root_reg["nestedStacks"]] == list(stacks)
    for nested in root_reg["nestedStacks"]:
        url = stacks[nested["logicalId"]]["Properties"]["TemplateURL"]
        assert f"templates/{url}" == nested["template"]


def test_foundation_deploys_data_before_network_and_marks_only_network_as_sam(registry: Any) -> None:
    nested = registry["roots"]["foundation"]["nestedStacks"]
    assert [n["logicalId"] for n in nested] == ["DataStack", "NetworkStack"]
    assert [n["logicalId"] for n in nested if n.get("sam")] == ["NetworkStack"]


@pytest.mark.parametrize("root_name,key", [("foundation", "root-foundation"), ("app", "root-app")])
def test_runtime_parameters_are_declared_by_the_root(registry: Any, templates: Any, root_name: Any, key: Any) -> None:
    declared = templates[key]["Parameters"]
    runtime = registry["roots"][root_name]["runtimeParameters"]
    assert [p for p in runtime if p not in declared] == []


@pytest.mark.parametrize("root_name,key", [("foundation", "root-foundation"), ("app", "root-app")])
def test_every_root_parameter_has_exactly_one_source(
    registry: Any, templates: Any, param_files: Any, root_name: Any, key: Any
) -> None:
    """Each required root parameter comes from the parameter file, the runtime list or the foundation outputs."""
    declared = templates[key]["Parameters"]
    runtime = set(registry["roots"][root_name]["runtimeParameters"])
    from_foundation = set(registry["roots"]["foundation"]["outputs"]) if root_name == "app" else set()
    for env, pf in param_files.items():
        static = set(pf["Parameters"])
        for pname, spec in declared.items():
            sources = [pname in static, pname in runtime, pname in from_foundation]
            if "Default" in spec:
                assert sum(sources) <= 1, (env, pname)
            else:
                assert sum(sources) == 1, (env, root_name, pname, sources)


def test_parameter_files_only_set_parameters_a_root_declares(templates: Any, param_files: Any) -> None:
    known = set(templates["root-foundation"]["Parameters"]) | set(templates["root-app"]["Parameters"])
    for env, pf in param_files.items():
        assert sorted(set(pf["Parameters"]) - known) == [], env


def test_parameter_files_have_both_envs_with_same_keys_and_string_values(param_files: Any) -> None:
    assert set(param_files) == {"dev", "prod"}
    assert set(param_files["dev"]["Parameters"]) == set(param_files["prod"]["Parameters"])
    for pf in param_files.values():
        assert all(isinstance(v, str) for v in pf["Parameters"].values())


def test_parameter_files_hold_no_secret_or_deploy_time_value(registry: Any, param_files: Any) -> None:
    runtime = set(registry["roots"]["foundation"]["runtimeParameters"]) | set(
        registry["roots"]["app"]["runtimeParameters"]
    )
    for env, pf in param_files.items():
        assert sorted(set(pf["Parameters"]) & runtime) == [], env
        assert not re.search(r"\d{12}|@", json.dumps(pf)), env


def test_certificate_parameter_matches_registry(registry: Any, param_files: Any) -> None:
    for env, pf in param_files.items():
        assert pf["Parameters"]["CertificateArn"] == registry["certificateParameter"][env]
        assert registry["certificateParameter"][env] == f"/oecalc/{env}/api-certificate-arn"


def test_load_balancer_logs_go_to_the_shared_bucket(registry: Any, param_files: Any, templates: Any) -> None:
    for pf in param_files.values():
        assert pf["Parameters"]["AlbLogsBucketName"] == registry["albAccessLogsBucketParameter"]
    balancer = templates["nested/app"]["Resources"]["LoadBalancer"]["Properties"]
    attributes = {item["Key"]: item["Value"] for item in balancer["LoadBalancerAttributes"]}
    prefix = f"{registry['repository']}/${{EnvType}}"
    assert prefix in str(attributes["access_logs.s3.prefix"])
    assert "AlbLogsBucketName" in str(attributes["access_logs.s3.bucket"])


def test_api_contract_parameters_follow_the_naming_and_must_not_exist_list(registry: Any) -> None:
    for env in ("dev", "prod"):
        expected = [
            f"/oecalc/{env}/api-backends/instance/dns-name",
            f"/oecalc/{env}/api-backends/instance/hosted-zone-id",
        ]
        assert registry["apiContractParameters"][env] == expected
        assert registry["mustNotExist"][env]["ssmParameters"] == expected


def test_root_stack_names_follow_the_naming_pattern(registry: Any) -> None:
    for env, spec in registry["environments"].items():
        assert spec["rootStacks"] == {
            "foundation": f"stk-useast2-oecalc-instance-foundation-{env}",
            "app": f"stk-useast2-oecalc-instance-app-{env}",
        }
        assert spec["region"] == "us-east-2"


def test_foundation_outputs_in_registry_exist_on_the_foundation_root(registry: Any, templates: Any) -> None:
    outputs = templates["root-foundation"]["Outputs"]
    listed = registry["roots"]["foundation"]["outputs"]
    assert len(listed) == len(set(listed))
    assert [o for o in listed if o not in outputs] == []
    assert [o for o in outputs if o not in listed] == []


def test_foundation_outputs_are_nested_outputs_and_exist_there(registry: Any, templates: Any) -> None:
    outputs = templates["root-foundation"]["Outputs"]
    for name, out in outputs.items():
        ref = out["Value"]["Fn::GetAtt"]
        stack, attr = ref.split(".", 1) if isinstance(ref, str) else (ref[0], ref[1])
        nested_tpl = {"DataStack": "nested/data", "NetworkStack": "nested/network"}[stack]
        assert attr == f"Outputs.{name}", name
        assert name in templates[nested_tpl]["Outputs"], (stack, name)


def test_every_foundation_output_is_a_typed_parameter_of_the_app_root_and_reaches_the_app(
    registry: Any, templates: Any
) -> None:
    root_app = templates["root-app"]
    passed = root_app["Resources"]["AppStack"]["Properties"]["Parameters"]
    for name in registry["roots"]["foundation"]["outputs"]:
        assert root_app["Parameters"][name]["Type"] == "String", name
        assert "Default" not in root_app["Parameters"][name], name
        assert passed[name] == {"Ref": name}, name
        assert name in templates["nested/app"]["Parameters"], name


def test_optional_foundation_outputs_use_a_sentinel_not_empty(registry: Any, templates: Any) -> None:
    for name in ("NatGatewayId", "SwitchFunctionName", "SwitchDlqName"):
        pattern = templates["root-app"]["Parameters"][name]["AllowedPattern"]
        assert re.fullmatch(pattern, "none"), name
        assert not re.fullmatch(pattern, ""), name
    assert "sentinel" in registry["description"] or '"none"' in registry["description"]


@pytest.mark.parametrize("root_key", ["root-foundation", "root-app"])
def test_root_passes_every_required_nested_parameter_and_only_declared_ones(templates: Any, root_key: Any) -> None:
    for logical_id, stack in nested_stacks(templates[root_key]).items():
        nested = templates[f"nested/{Path(stack['Properties']['TemplateURL']).stem}"]
        declared = nested["Parameters"]
        passed = stack["Properties"]["Parameters"]
        assert sorted(set(passed) - set(declared)) == [], logical_id
        required = {p for p, spec in declared.items() if "Default" not in spec}
        assert sorted(required - set(passed)) == [], logical_id


@pytest.mark.parametrize("root_key", ["root-foundation", "root-app"])
def test_root_parameter_references_resolve(templates: Any, root_key: Any) -> None:
    tpl = templates[root_key]
    for logical_id, stack in nested_stacks(tpl).items():
        for pname, value in stack["Properties"]["Parameters"].items():
            if "Ref" in value:
                ref = value["Ref"]
                assert ref.startswith("AWS::") or ref in tpl["Parameters"], (logical_id, pname)
            else:
                att = value["Fn::GetAtt"]
                src, attr = att.split(".", 1) if isinstance(att, str) else (att[0], att[1])
                nested = templates["nested/" + Path(tpl["Resources"][src]["Properties"]["TemplateURL"]).stem]
                assert attr.removeprefix("Outputs.") in nested["Outputs"], (logical_id, pname)


def test_prod_flow_log_uses_the_data_key(templates: Any) -> None:
    """R3 exception: the network stack takes KeyArn from the data stack."""
    network = templates["nested/network"]
    assert "KeyArn" in network["Parameters"]
    root = templates["root-foundation"]["Resources"]["NetworkStack"]["Properties"]["Parameters"]
    assert root["KeyArn"] == {"Fn::GetAtt": "DataStack.Outputs.KeyArn"}


# ---------------------------------------------------------------------------------------------------------
# R15: prod stack policy
# ---------------------------------------------------------------------------------------------------------
PROTECTED = {"HistoryTable", "KeyProd", "BackupVault"}


def denied(policy: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Logical ids and resource types that a policy denies to replace and delete."""
    ids: set[str] = set()
    types: set[str] = set()
    for st in policy["Statement"]:
        actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        if st["Effect"] == "Deny" and {"Update:Replace", "Update:Delete"} <= set(actions):
            resources = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
            ids |= {r.removeprefix("LogicalResourceId/") for r in resources if r != "*"}
            if "Condition" in st:
                assert resources == ["*"]
                types |= set(st["Condition"]["StringEquals"]["ResourceType"])
    return ids, types


def resources_in(template: dict[str, Any], env: str) -> dict[str, str]:
    """Logical id -> type of the resources CloudFormation creates in `env`."""
    created = {"IsProd": env == "prod", "IsDev": env == "dev"}
    resources = template["Resources"].items()
    return {k: v["Type"] for k, v in resources if "Condition" not in v or created[v["Condition"]]}


@pytest.fixture(scope="module")
def prod_policy(registry: dict[str, Any]) -> dict[str, Any]:
    """The nested data stack policy (registry key DataStack): protects the data resources."""
    name = registry["prodStackPolicies"]["foundation"]["DataStack"]
    policy: dict[str, Any] = json.loads((TEMPLATES / name).read_text(encoding="utf-8"))
    return policy


@pytest.fixture(scope="module")
def root_policy(registry: dict[str, Any]) -> dict[str, Any]:
    name = registry["prodStackPolicies"]["foundation"]["root"]
    policy: dict[str, Any] = json.loads((TEMPLATES / name).read_text(encoding="utf-8"))
    return policy


def test_prod_data_policy_protects_the_data_resources(templates: Any, prod_policy: dict[str, Any]) -> None:
    ids, types = denied(prod_policy)
    data = resources_in(templates["nested/data"], "prod")
    assert {k for k, t in data.items() if t in types or k in ids} == PROTECTED


def test_prod_root_policy_protects_the_data_stack(root_policy: dict[str, Any]) -> None:
    assert denied(root_policy) == ({"DataStack"}, set())


def test_prod_policies_name_only_ids_that_their_stack_has(registry: Any, templates: Any) -> None:
    """CloudFormation refuses an unknown logical id. A nested policy is also rehearsed on the dev stack."""
    for target, name in registry["prodStackPolicies"]["foundation"].items():
        nested = {n["logicalId"]: n["template"] for n in registry["roots"]["foundation"]["nestedStacks"]}
        template = templates["root-foundation" if target == "root" else f"nested/{Path(nested[target]).stem}"]
        ids, _ = denied(json.loads((TEMPLATES / name).read_text(encoding="utf-8")))
        for env in ("prod",) if target == "root" else ("prod", "dev"):
            assert ids <= set(resources_in(template, env)), (target, env)


@pytest.mark.parametrize("fixture", ["prod_policy", "root_policy"])
def test_prod_policy_allows_other_updates_and_no_statement_denies_everything(
    fixture: str, request: pytest.FixtureRequest
) -> None:
    policy = request.getfixturevalue(fixture)
    allow = [s for s in policy["Statement"] if s["Effect"] == "Allow"]
    assert [(s["Action"], s["Principal"], s["Resource"]) for s in allow] == [("Update:*", "*", "*")]
    assert all(s["Resource"] != "*" or "Condition" in s for s in policy["Statement"] if s["Effect"] == "Deny")


def test_prod_policy_files_listed_in_the_registry_exist(registry: dict[str, Any]) -> None:
    for target, name in registry["prodStackPolicies"]["foundation"].items():
        assert (TEMPLATES / name).is_file(), target
    assert set(registry["prodStackPolicies"]["foundation"]) == {"root", "DataStack"}


def test_policy_checker_detects_a_missing_protected_type(templates: Any, prod_policy: dict[str, Any]) -> None:
    broken = json.loads(json.dumps(prod_policy))
    broken["Statement"][1]["Condition"]["StringEquals"]["ResourceType"].remove("AWS::KMS::Key")
    data = resources_in(templates["nested/data"], "prod")
    assert {k for k, t in data.items() if t in denied(broken)[1]} != PROTECTED


def test_deploy_failed_rule_watches_the_root_stack_name_parameter(templates: dict[str, Any]) -> None:
    app = templates["nested/app"]
    assert app["Parameters"]["RootStackName"]["Type"] == "String"
    prefixes = [
        r["prefix"]["Fn::Sub"] for r in app["Resources"]["DeployFailedRule"]["Properties"]["EventPattern"]["resources"]
    ]
    assert [p.split("stack/", 1)[1] for p in prefixes] == ["${RootStackName}/", "${RootStackName}-"]


def test_root_app_passes_its_own_stack_name_as_root_stack_name(templates: dict[str, Any]) -> None:
    passed = templates["root-app"]["Resources"]["AppStack"]["Properties"]["Parameters"]
    assert passed["RootStackName"] == {"Ref": "AWS::StackName"}


def test_nat_switch_may_read_the_network_stack_it_is_told_about(templates: dict[str, Any]) -> None:
    resources = templates["nested/network"]["Resources"]
    ref = resources["SwitchFunction"]["Properties"]["Environment"]["Variables"]["NETWORK_STACK_NAME"]["Ref"]
    statements = [
        s for p in resources["SwitchRole"]["Properties"]["Policies"] for s in p["PolicyDocument"]["Statement"]
    ]
    allowed = next(s for s in statements if s.get("Sid") == "ReadTheStackStatusOfThisProject")["Resource"]
    assert any(r["Fn::Sub"].endswith(f":stack/${{{ref}}}/*") for r in allowed)


def test_credits_alarm_reads_the_group_metric_and_tolerates_a_new_instance(templates: dict[str, Any]) -> None:
    alarm = templates["nested/app"]["Resources"]["AlarmCreditsLow"]["Properties"]
    assert (alarm["MetricName"], alarm["Dimensions"][0]["Name"], alarm["Threshold"], alarm["EvaluationPeriods"]) == (
        "CPUCreditBalance",
        "AutoScalingGroupName",
        5,
        12,
    )


def test_nat_switch_has_256_mb(templates: dict[str, Any]) -> None:
    assert templates["nested/network"]["Resources"]["SwitchFunction"]["Properties"]["MemorySize"] == 256


def test_nat_switch_custom_resource_token_does_not_follow_function_changes(templates: dict[str, Any]) -> None:
    custom = templates["nested/network"]["Resources"]["NatSwitchCustomResource"]
    assert "Fn::Sub" in custom["Properties"]["ServiceToken"] and "SwitchFunction" in custom["DependsOn"]


def test_nat_switch_request_tags_condition_only_the_new_gateway(templates: dict[str, Any]) -> None:
    policies = templates["nested/network"]["Resources"]["SwitchRole"]["Properties"]["Policies"]
    creates = [
        (str(s.get("Resource")).count(":natgateway/"), str(s.get("Resource")).count("arn:"), "Condition" in s)
        for p in policies
        for s in p["PolicyDocument"]["Statement"]
        if s["Action"] == "ec2:CreateNatGateway"
    ]
    assert creates == [(1, 1, True), (0, 3, False)]


def test_backup_rule_matches_restore_jobs_by_status(templates: dict[str, Any]) -> None:
    pattern = templates["nested/data"]["Resources"]["BackupJobFailedRule"]["Properties"]["EventPattern"]
    assert {"status": ["FAILED", "ABORTED"]} in pattern["detail"]["$or"]


def test_both_keys_let_eventbridge_use_them_without_source_conditions(templates: dict[str, Any]) -> None:
    for key in ("KeyProd", "KeyDev"):
        statements = templates["nested/data"]["Resources"][key]["Properties"]["KeyPolicy"]["Statement"]
        events = [s for s in statements if s["Principal"].get("Service") == "events.amazonaws.com"]
        assert [(s["Action"], "Condition" in s) for s in events] == [(["kms:Decrypt", "kms:GenerateDataKey*"], False)]


def test_no_template_holds_checkov_metadata() -> None:
    found = [p.name for p in TEMPLATES.rglob("*.yaml") if "checkov" in p.read_text(encoding="utf-8").lower()]
    assert found == []


def test_unresolved_root_reference_is_still_detected() -> None:
    tpl: dict[str, Any] = {"Parameters": {"A": {}}}
    refs = [{"Ref": "AWS::StackName"}, {"Ref": "A"}, {"Ref": "Missing"}]
    bad = [r["Ref"] for r in refs if not (r["Ref"].startswith("AWS::") or r["Ref"] in tpl["Parameters"])]
    assert bad == ["Missing"]
