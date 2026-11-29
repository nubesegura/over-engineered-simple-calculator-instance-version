from calculator_core.domain.errors import InvalidInputError


class InvalidQueryError(InvalidInputError):
    """Invalid query parameters (limit, cursor). Translated to 400."""

    code = "INVALID_QUERY"
