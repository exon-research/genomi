"""Coordinate checks for operations that consume a selected index without liftover."""

from ..runtime.liftover import normalize_build


class AgiBuildMismatch(ValueError):
    def __init__(self, requested: str, actual: str):
        self.requested = requested
        self.actual = actual
        super().__init__(
            "Requested genome build differs from the selected Active Genome Index."
        )


def require_agi_build(requested: str | None, actual: str | None) -> str | None:
    if not actual or actual == "auto":
        return requested
    if (
        requested
        and requested != "auto"
        and normalize_build(requested) != normalize_build(actual)
    ):
        raise AgiBuildMismatch(requested, actual)
    return actual
