"""Bind coordinate limits to the retained index, independently of call quality."""

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from ..runtime.liftover import normalize_build
from ..runtime.static_dependencies import infer_genome_build_from_metadata
from ._agi_schema import read_header_from_active_genome_index
from .coordinate_build import ContigBounds, require_agi_build


def read_agi_bounds(
    connection: sqlite3.Connection, requested: str | None = None, *, default_build: str | None = None,
    meta: Sequence[str] | None = None,
) -> tuple[str | None, ContigBounds]:
    """Resolve the assembly and declared lengths once for a batch of observations."""
    row = connection.execute("select value from metadata where key = 'genome_build'").fetchone()
    stored = json.loads(row[0]) if row else None
    if meta is None:
        meta = read_header_from_active_genome_index(connection).meta
    if not stored or stored == "auto":
        stored = infer_genome_build_from_metadata(meta)
    requested = (requested or "auto").strip()
    build = require_agi_build(None if requested.lower() == "auto" else requested, stored)
    build = normalize_build(build) if build else default_build
    return build, ContigBounds(meta, build)


def evidence_exclusion(
    bounds: ContigBounds, chrom: str, start: int, end: int, records: Sequence[dict[str, Any]],
) -> str | None:
    """A valid target cannot inherit evidence from an overhanging call or block."""
    if reason := bounds.span_exclusion(chrom, start, end):
        return reason
    for row in records:
        if reason := bounds.span_exclusion(row["chrom"], row["pos"], row["end"], row["ref"]):
            return reason
    return None
