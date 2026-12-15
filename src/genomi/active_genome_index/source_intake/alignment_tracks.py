"""Retain compact alignment measurements before retiring private intermediates."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from .._agi_schema import _active_genome_index_build_lock, _upsert_metadata, connect_existing
from ..alignment_depth import iter_depth_tiles
from ..alignment_reference import alignment_header, sample_name
from ..depth_storage import store_depth
from ..identity import source_content_sha256
from .read_identity import alignment_signature


def add_alignment_tracks(path: Path, alignment: Path, reference: Path) -> None:
    header = alignment_header(alignment, cram=False)
    contigs = {row["SN"].removeprefix("chr"): [row["LN"], row.get("M5", "").lower()]
               for row in header.get("SQ", ())}
    label = sample_name(header)
    signature = alignment_signature(alignment)
    with _active_genome_index_build_lock(path), closing(connect_existing(path)) as db:
        with db:
            db.execute("drop table if exists agi_depth_blocks")
            store_depth(db, 0, iter_depth_tiles(alignment))
            _upsert_metadata(db, "agi_read_signatures", {"0": signature})
            _upsert_metadata(db, "agi_alignment_contigs", contigs)
            if label:
                _upsert_metadata(db, "agi_alignment_sample", label)
            _upsert_metadata(db, "reference_content_sha256", source_content_sha256(reference))
