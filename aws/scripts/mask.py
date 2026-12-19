"""Masking of identifying values (design finding S1).

Every value that identifies the account or a resource (output values, ARNs, ids, endpoints, bucket names,
SSM values, tokens) is announced to the runner with `::add-mask::` before any line can show it.
Short values that identify nothing (ports, flags, plain words) are skipped, because masking them would
only scramble the log. A value with a line break is refused: it could carry a second workflow command.

The helpers never write to `GITHUB_OUTPUT`, the step summary, an artifact or an annotation; callers
pass only labels and counts to those.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from iac_common import Emit, ScriptError

MIN_LENGTH = 8
FORCED_MIN_LENGTH = 4
# Output keys that always name an identifier, whatever the value looks like.
_IDENTIFIER_KEY = re.compile(r"(Arn|Id|Ids|Uri|Address|Endpoint|Identifier|BucketName|FunctionName)$")
_STRUCTURE = ":/."


def mask_line(value: str) -> str:
    """The workflow command that hides a value from the logs."""
    return f"::add-mask::{value}"


def is_identifying(value: str) -> bool:
    """True when a value can identify the account or a resource and so must be masked."""
    text = value.strip()
    if len(text) < MIN_LENGTH:
        return False
    return any(char in _STRUCTURE for char in text) or any(char.isdigit() for char in text)


class Masker:
    """Emits the mask command once per value and hides the known values in text from other tools."""

    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        self._masked: set[str] = set()

    def mask(self, value: str, *, always: bool = False) -> None:
        """Mask the value, and each part of a comma separated list, when it is identifying.

        `always` is for a value that is known to be an identifier (a bucket name, an account id, a password):
        it is masked whatever its shape, unless it is empty.
        """
        text = value.strip()
        if "\n" in text or "\r" in text:
            raise ScriptError("a value to mask holds a line break")
        for candidate in (text, *(part.strip() for part in text.split(","))):
            if candidate and candidate not in self._masked and (always or is_identifying(candidate)):
                self._masked.add(candidate)
                self._emit(mask_line(candidate))

    def mask_many(self, values: Iterable[str], *, always: bool = False) -> None:
        for value in values:
            self.mask(value, always=always)

    def mask_outputs(self, outputs: Mapping[str, str]) -> None:
        """Mask every identifying value of a stack output map, before any key or value is used."""
        for key, value in outputs.items():
            self.mask(value, always=bool(_IDENTIFIER_KEY.search(key)) and len(value.strip()) >= FORCED_MIN_LENGTH)

    def is_masked(self, value: str) -> bool:
        return value.strip() in self._masked

    def scrub(self, text: str) -> str:
        """Replace every masked value found in text (longest first, so a list hides before its parts)."""
        for value in sorted(self._masked, key=len, reverse=True):
            text = text.replace(value, "***")
        return text
