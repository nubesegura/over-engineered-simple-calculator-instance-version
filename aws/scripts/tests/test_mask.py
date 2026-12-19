"""Masking helper (S1): what is masked, how often, and what can never be injected."""

from __future__ import annotations

import pytest

from fakes import Output
from iac_common import ScriptError
from mask import Masker, is_identifying, mask_line


@pytest.mark.parametrize(
    "value",
    [
        "arn:aws:kms:us-east-2:123456789012:key/abc",
        "vpc-0123456789abcdef0",
        "123456789012.dkr.ecr.us-east-2.amazonaws.com/repo",
        "db.cluster-fake.us-east-2.rds.amazonaws.com",
        "bucket-name-0042",
    ],
)
def test_identifying_values(value: str) -> None:
    assert is_identifying(value)


@pytest.mark.parametrize("value", ["5432", "6379", "true", "dev", "calculator", "", "  ", "12345"])
def test_short_or_plain_values_are_skipped(value: str) -> None:
    assert not is_identifying(value)


def test_a_value_is_masked_once() -> None:
    out = Output()
    masker = Masker(out)
    masker.mask("vpc-0123456789abcdef0")
    masker.mask(" vpc-0123456789abcdef0 ")
    assert out.lines == [mask_line("vpc-0123456789abcdef0")]
    assert masker.is_masked("vpc-0123456789abcdef0")


def test_a_list_is_masked_whole_and_by_part() -> None:
    out = Output()
    Masker(out).mask("subnet-0aaa1111,subnet-0bbb2222")
    assert out.lines == [
        "::add-mask::subnet-0aaa1111,subnet-0bbb2222",
        "::add-mask::subnet-0aaa1111",
        "::add-mask::subnet-0bbb2222",
    ]


def test_always_masks_a_plain_name_but_not_an_empty_value() -> None:
    out = Output()
    masker = Masker(out)
    masker.mask("plainbucket", always=True)
    masker.mask("  ", always=True)
    assert out.lines == ["::add-mask::plainbucket"]


@pytest.mark.parametrize("value", ["abc\n::set-output name=x::y", "abc\r::error::x"])
def test_a_value_with_a_line_break_cannot_inject_a_command(value: str) -> None:
    out = Output()
    with pytest.raises(ScriptError, match="line break"):
        Masker(out).mask(value, always=True)
    assert out.lines == []


def test_outputs_are_masked_by_shape_and_by_key() -> None:
    out = Output()
    Masker(out).mask_outputs(
        {"DbPort": "5432", "DbName": "calculator", "KmsKeyArn": "arn:aws:kms:x:1:key/k", "ClusterId": "plain-id"}
    )
    assert out.lines == ["::add-mask::arn:aws:kms:x:1:key/k", "::add-mask::plain-id"]


def test_scrub_hides_known_values_longest_first() -> None:
    masker = Masker(Output())
    masker.mask("subnet-0aaa1111,subnet-0bbb2222")
    text = masker.scrub("failed for subnet-0aaa1111,subnet-0bbb2222 and subnet-0aaa1111")
    assert text == "failed for *** and ***"
