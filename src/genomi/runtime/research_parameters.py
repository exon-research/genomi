"""Operation-local research parameters shared by the catalog and evidence code."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


class InvalidResearchParameter(ValueError):
    """A threshold is out of range or unavailable on this operation."""


@dataclass(frozen=True)
class IntegerParameter:
    name: str
    default: int
    minimum: int
    maximum: int

    def schema(self):
        return {"type": "integer", "default": self.default, "minimum": self.minimum, "maximum": self.maximum}

    def value(self):
        return _values.get().get(self.name, self.default)


READ_DEPTH = IntegerParameter("min_read_depth", 10, 1, 255)
REFERENCE_PAIRS = IntegerParameter("min_reference_pairs", 5, 1, 128)
DIRECTION = IntegerParameter("min_reads_per_direction", 2, 1, 255)
TRACT_PAIRS = IntegerParameter("min_pairs_per_tract", 3, 1, 128)
BLOCK_DEPTH = IntegerParameter("min_block_depth", 10, 1, 255)

_GROUPS = {
    "retained_reads": (READ_DEPTH, REFERENCE_PAIRS, DIRECTION),
    "repeat_support": (TRACT_PAIRS,),
    "block_sensitivity": (BLOCK_DEPTH,),
}
_PARAMETERS = {p.name: p for group in _GROUPS.values() for p in group}
_values: ContextVar[dict[str, int]] = ContextVar("research_parameters", default={})


def parameter_groups():
    return {name: {"properties": {p.name: p.schema() for p in group}} for name, group in _GROUPS.items()}


@contextmanager
def research_parameters(properties, params):
    """Bind declared overrides only, resetting even for nested operations or failures."""
    overrides = {}
    for name in _PARAMETERS.keys() & params.keys():
        p = _PARAMETERS[name]
        if name not in properties:
            raise InvalidResearchParameter(f"Unsupported research parameter: {name}")
        value = params[name]
        if type(value) is not int or not p.minimum <= value <= p.maximum:
            raise InvalidResearchParameter(f"{name} requires an integer in [{p.minimum}, {p.maximum}]")
        overrides[name] = value
    token = _values.set(overrides)
    try:
        yield
    finally:
        _values.reset(token)
