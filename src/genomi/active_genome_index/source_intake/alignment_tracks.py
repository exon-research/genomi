"""Retain compact alignment measurements before retiring private intermediates."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from .._agi_schema import _active_genome_index_build_lock, _upsert_metadata, connect_existing
from ..alignment_depth import iter_depth_tiles
from ..alignment_reference import alignment_header, is_cram, sample_name
from ..depth_storage import store_depth
from ..identity import source_content_sha256
from ..import_space import check_workspace
from .read_identity import checked_signature


def add_alignment_tracks(path: Path, alignment: Path, reference: Path, expected_reads=None, *,
                         fastq_paths=None, build=None) -> None:
    header = alignment_header(alignment, cram=is_cram(alignment))
    contigs = {row["SN"].removeprefix("chr"): [row["LN"], row.get("M5", "").lower()]
               for row in header.get("SQ", ())}
    label = sample_name(header)
    signature = checked_signature(alignment, reference, expected_reads)
    if fastq_paths:
        from ..reader import ActiveGenomeIndexNeed, open_reader
        reader = open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE, genome_build=build)
    with _active_genome_index_build_lock(path), closing(connect_existing(path)) as db:
        with db:
            check_workspace(db)
            if fastq_paths:
                from ..read_capture import TABLES
                from .targeted import collect
                for name in TABLES:
                    db.execute(f"drop table if exists {name}")
                collect(db, 0, 0, list(map(str, fastq_paths)), reader, reference, path.parent,
                        verified_alignment=True)
            from .. import genome_tracks
            from .projection import project
            for name in genome_tracks.TABLES:
                db.execute(f"drop table if exists {name}")
            project(db, 0, reference, path.parent, alignment=alignment)
            db.execute("drop table if exists agi_depth_blocks")
            store_depth(db, 0, iter_depth_tiles(alignment, reference))
            _upsert_metadata(db, "agi_read_signatures", {"0": signature})
            _upsert_metadata(db, "agi_alignment_contigs", contigs)
            if label:
                _upsert_metadata(db, "agi_alignment_sample", label)
            _upsert_metadata(db, "reference_content_sha256", source_content_sha256(reference))
