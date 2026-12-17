"""Compose research controls once for discovery, validation and per-call use."""

from contextlib import contextmanager

from .parameter_types import InvalidResearchParameter, values
from .parameters import ancestry, evidence, observations, phenotype, prs

_MODULES = (ancestry, evidence, observations, phenotype, prs)
_GROUPS = {name: group for module in _MODULES for name, group in module.GROUPS.items()}
_PARAMETERS = {p.name: p for group in _GROUPS.values() for p in group}


def parameter_groups():
    return {name: {"properties": {p.name: p.schema() for p in group}} for name, group in _GROUPS.items()}


def declared_controls(properties):
    """Native arguments may share a name while having different domains."""
    return {key: _PARAMETERS[key] for key in properties.keys() & _PARAMETERS.keys()
            if properties[key] == _PARAMETERS[key].schema()}


def forwarded_controls(properties):
    """Forward explicit overrides only to child operations that consume them."""
    active = values.get()
    return {key: active[key] for key in declared_controls(properties) if key in active}


@contextmanager
def research_parameters(properties, params):
    """Reset even for nested operations and exceptions, before returning to the caller."""
    overrides = {}
    controls = declared_controls(properties)
    for name in _PARAMETERS.keys() & params.keys():
        if name not in properties:
            raise InvalidResearchParameter(f"Unsupported research parameter: {name}")
        if name in controls:
            controls[name].validate(params[name])
            overrides[name] = params[name]
    token = values.set(overrides)
    try:
        if overrides:
            ancestry.validate()
            evidence.validate()
            prs.validate()
        yield overrides
    finally:
        values.reset(token)
