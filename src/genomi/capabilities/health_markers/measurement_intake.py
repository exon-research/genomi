"""Validate user-supplied lab measurements against the declared analyte scope.

A measurement is accepted only when its analyte is declared, its unit is one
that analyte is reported in, its value lies in that unit's accepted range, and
its date is a calendar date that has happened. Anything else is refused with
the fact that puts it outside the scope, and is never paired with a genotype.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta
from typing import Any

from . import measurement_catalog

JsonObject = dict[str, Any]

MEASUREMENT_FIELDS = ("analyte", "value", "unit", "date")

REQUIRED_FIELD_MISSING = "required_field_missing"
ANALYTE_NOT_DECLARED = "analyte_not_declared"
UNIT_NOT_DECLARED_FOR_ANALYTE = "unit_not_declared_for_analyte"
VALUE_NOT_A_NUMBER = "value_not_a_number"
VALUE_OUTSIDE_ACCEPTED_RANGE = "value_outside_accepted_range"
DATE_NOT_A_CALENDAR_DATE = "date_not_a_calendar_date"
DATE_IN_FUTURE = "date_in_future"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A measurement dated "today" where the person is can be a day ahead of this machine's date.
_TIME_ZONE_ALLOWANCE = timedelta(days=1)


def validate_measurements(measurements: list[Any], *, today: date) -> tuple[list[JsonObject], list[JsonObject]]:
    """Split supplied measurements into accepted and refused rows.

    An accepted row keeps the value and unit as supplied and adds
    ``compared_value`` / ``compared_unit``: the same quantity in the unit its
    thresholds are stored in. A refused row keeps the supplied fields, its
    1-based ``position`` in the request, and the ``refusal_reason``.
    """

    accepted: list[JsonObject] = []
    refused: list[JsonObject] = []
    for position, supplied in enumerate(measurements, start=1):
        fields = supplied if isinstance(supplied, dict) else {}
        row: JsonObject = {
            key: fields[key] for key in MEASUREMENT_FIELDS if isinstance(fields.get(key), (str, int, float))
        }
        refusal = _refusal(fields, today=today)
        if refusal:
            refused.append({"position": position, **row, **refusal})
            continue
        unit = canonical_unit(fields["unit"])
        compared_unit, factor = _compared_unit(fields["analyte"], unit)
        accepted.append(
            {
                **row,
                "unit": unit,
                "compared_value": round(fields["value"] * factor, 6),
                "compared_unit": compared_unit,
            }
        )
    return accepted, refused


def canonical_unit(unit: object) -> str | None:
    """The declared spelling of a unit, or ``None`` when the unit is not declared at all."""

    if not isinstance(unit, str):
        return None
    key = "".join(unit.split()).lower().replace("μ", "µ")
    return measurement_catalog.UNIT_SPELLINGS.get(key)


def _refusal(fields: JsonObject, *, today: date) -> JsonObject | None:
    missing = [key for key in MEASUREMENT_FIELDS if fields.get(key) in (None, "")]
    if missing:
        return {"refusal_reason": REQUIRED_FIELD_MISSING, "missing_fields": missing}
    analyte = fields["analyte"]
    if not isinstance(analyte, str) or analyte not in measurement_catalog.ANALYTES:
        return {"refusal_reason": ANALYTE_NOT_DECLARED}
    unit = canonical_unit(fields["unit"])
    declared_units = measurement_catalog.accepted_units(analyte)
    if unit not in declared_units:
        return {"refusal_reason": UNIT_NOT_DECLARED_FOR_ANALYTE, "declared_units": declared_units}
    value = fields["value"]
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        return {"refusal_reason": VALUE_NOT_A_NUMBER}
    low, high = measurement_catalog.accepted_range(analyte, unit)
    if not low <= value <= high:
        return {
            "refusal_reason": VALUE_OUTSIDE_ACCEPTED_RANGE,
            "accepted_range": [low, high],
            "accepted_range_unit": unit,
            "declared_units": declared_units,
        }
    measured_on = _calendar_date(fields["date"])
    if measured_on is None:
        return {"refusal_reason": DATE_NOT_A_CALENDAR_DATE, "date_format": "YYYY-MM-DD"}
    if measured_on > today + _TIME_ZONE_ALLOWANCE:
        return {"refusal_reason": DATE_IN_FUTURE}
    return None


def _compared_unit(analyte: str, unit: str) -> tuple[str, float]:
    """The unit this analyte's thresholds are stored in for ``unit``, and the exact factor to it."""

    return measurement_catalog.ANALYTES[analyte].get("same_quantity_units", {}).get(unit, (unit, 1))


def _calendar_date(value: object) -> date | None:
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
