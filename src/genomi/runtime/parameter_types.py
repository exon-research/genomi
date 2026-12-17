"""Research controls shared by tool schemas and per-call computations."""

from contextvars import ContextVar
from dataclasses import dataclass
import math
from typing import ClassVar


class InvalidResearchParameter(ValueError):
    """A threshold is out of range or unavailable on this operation."""


values: ContextVar[dict[str, int | float | str]] = ContextVar("research_parameters", default={})


@dataclass(frozen=True)
class NumberParameter:
    name: str
    default: float
    minimum: float
    maximum: float
    kind: ClassVar[str] = "number"

    def schema(self):
        return {"type": self.kind, "default": self.default, "minimum": self.minimum, "maximum": self.maximum}

    def value(self):
        return values.get().get(self.name, self.default)

    def validate(self, value):
        valid = type(value) is int or (
            self.kind == "number" and type(value) is float and math.isfinite(value)
        )
        if not valid or not self.minimum <= value <= self.maximum:
            raise InvalidResearchParameter(
                f"{self.name} requires {self.kind} in [{self.minimum}, {self.maximum}]"
            )


@dataclass(frozen=True)
class IntegerParameter(NumberParameter):
    default: int
    minimum: int
    maximum: int
    kind: ClassVar[str] = "integer"


@dataclass(frozen=True)
class ChoiceParameter:
    name: str
    default: str | bool
    choices: tuple[str, ...] = ()

    def schema(self):
        if type(self.default) is bool:
            return {"type": "boolean", "default": self.default}
        return {"type": "string", "enum": list(self.choices), "default": self.default}

    def value(self):
        return values.get().get(self.name, self.default)

    def validate(self, value):
        if type(value) is not type(self.default) or (self.choices and value not in self.choices):
            raise InvalidResearchParameter(f"Invalid choice for {self.name}")
