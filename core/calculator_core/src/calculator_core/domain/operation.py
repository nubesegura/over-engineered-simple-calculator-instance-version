from decimal import Decimal
from enum import Enum

from calculator_core.domain.errors import DivisionByZeroError, ResultOutOfRangeError
from calculator_core.domain.operand import validate_operand


class Operation(Enum):
    """Supported operations. Each member knows how to compute itself."""

    ADD = "add"
    SUB = "sub"
    MUL = "mul"
    DIV = "div"

    def calculate(self, a: Decimal, b: Decimal) -> Decimal:
        validate_operand(a)
        validate_operand(b)
        try:
            return self._apply(a, b)
        except ArithmeticError as error:
            # DivisionByZeroError is not an ArithmeticError, so it propagates unchanged.
            raise ResultOutOfRangeError("The result is out of the supported range.") from error

    def _apply(self, a: Decimal, b: Decimal) -> Decimal:
        match self:
            case Operation.ADD:
                return a + b
            case Operation.SUB:
                return a - b
            case Operation.MUL:
                return a * b
            case Operation.DIV:
                if b == 0:
                    raise DivisionByZeroError()
                return a / b
