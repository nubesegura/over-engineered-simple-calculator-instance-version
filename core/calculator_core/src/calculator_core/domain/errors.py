"""Error taxonomy shared by every layer.

- `CalculatorError`: base class; every error carries a stable, machine-readable `code`.
- `InvalidInputError`: the caller's input was rejected. Translated to 4xx and never
  notified as an incident. Adapters catch this class, not a list of subclasses.
- `InfrastructureError`: an adapter failed (network, bus, database). Translated to 5xx
  and notified.

Any other exception is an unexpected failure and is also translated to 5xx.
"""


class CalculatorError(Exception):
    """Base class of every error raised on purpose by `calculator_core`."""

    code = "INTERNAL_ERROR"


class InvalidInputError(CalculatorError):
    """The caller's input was rejected. Translated to 4xx and never notified."""

    code = "INVALID_INPUT"


class InvalidOperandError(InvalidInputError):
    """An operand is not a number, not finite, out of range or too precise."""

    code = "INVALID_OPERAND"


class AuthenticationError(InvalidInputError):
    """The caller's token is missing, malformed, not verified or has the wrong claims."""

    code = "UNAUTHORIZED"


class DivisionByZeroError(InvalidInputError):
    """The divisor is zero in any written form."""

    code = "DIVISION_BY_ZERO"

    def __init__(self) -> None:
        super().__init__("Division by zero is not allowed.")


class ResultOutOfRangeError(InvalidInputError):
    """The arithmetic overflowed the supported decimal range."""

    code = "RESULT_OUT_OF_RANGE"


class InfrastructureError(CalculatorError):
    """An adapter failed. Translated to 500 and notified."""

    code = "INTERNAL_ERROR"

    def __init__(self, message: str, original_error: Exception | None = None) -> None:
        super().__init__(message)
        self.original_error = original_error


class ConfigurationError(CalculatorError):
    """A setting is missing or invalid. Fails at start; the message names the variable only."""

    code = "CONFIGURATION_ERROR"
