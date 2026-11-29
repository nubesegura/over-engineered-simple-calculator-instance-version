class AlwaysAlive:
    """Default for local runs: no worker process exists, so the sign of life is always fresh."""

    def seconds_since_last_sign(self) -> float:
        return 0.0
