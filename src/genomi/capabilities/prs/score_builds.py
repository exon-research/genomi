"""Assembly identity of the coordinates actually used by a PGS score."""

from __future__ import annotations

from typing import Any

from ...runtime import liftover

SUPPORTED_GENOME_BUILDS = ("GRCh37", "GRCh38")


def normalize_build(value: str) -> str:
    """Keep missing and unknown assemblies distinguishable from supported builds."""
    try:
        return liftover.normalize_build(value)
    except ValueError:
        return (value or "").strip()


def validate_coordinate_build(
    metadata: dict[str, Any], *, harmonized: bool, genome_build: str
) -> str | None:
    """Return the header field that proves the assembly, if supplied."""
    # PGS copies the original header into harmonized files. Its genome_build
    # describes chr_position even when hm_pos belongs to a different assembly.
    field = "hmpos_build" if harmonized else "genome_build"
    if field not in metadata:
        if "hmpos_build" in metadata or "genome_build" in metadata:
            raise ValueError(f"Missing {field} for the scoring file coordinate columns.")
        # Custom tables without any build metadata use the declared build.
        return None
    declared = normalize_build(str(metadata[field]))
    if declared != genome_build:
        raise ValueError(f"Scoring file {field}={declared!r} disagrees with {genome_build}.")
    return field
