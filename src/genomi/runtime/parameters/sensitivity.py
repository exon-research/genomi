"""Reproducible, paired comparisons. Only read thresholds change within a comparison."""

from contextlib import contextmanager

from ..parameter_types import values
from .observations import GROUPS


def _profiles(group, relaxed, strict):
    fields = GROUPS[group]
    def bind(numbers):
        result = {}
        for field, number in zip(fields, numbers, strict=True):
            field.validate(number)
            result[field.name] = number
        return result

    return {"default": bind(p.default for p in fields),
            "relaxed": bind(relaxed), "strict": bind(strict)}


READ_PROFILES = _profiles("retained_reads", (8, 3, 1), (15, 8, 3))
REPEAT_PROFILES = _profiles("repeat_support", (2, 0.20, 0.70), (6, 0.35, 0.80))


@contextmanager
def use_thresholds(thresholds):
    """Apply a validated preset without discarding caller-specific callset criteria."""
    token = values.set({**values.get(), **thresholds})
    try:
        yield
    finally:
        values.reset(token)
