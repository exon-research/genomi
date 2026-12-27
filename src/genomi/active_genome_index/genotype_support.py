"""Resolve exact alleles together and save their individual evidence in one transaction."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..evidence import connect_evidence, init_evidence_db
from ..runtime.external import utc_now
from .coordinate_build import ContigBounds
from .genotype_resolver import LocusResolver
from .observations import normalize_allele
from .reader import ActiveGenomeIndexReader

Allele = tuple[str, int, str, str]
JsonObject = dict[str, Any]


def observations(
    reader: ActiveGenomeIndexReader,
    alleles: Sequence[Allele],
    *,
    bounds: ContigBounds,
    reference_fasta: str | Path | None,
    min_depth: int,
    min_genotype_quality: int,
) -> list[JsonObject]:
    """Bind the calls, retained reads and tracks to the same read transaction."""
    from . import genome_tracks, read_capture
    from .retained_review import single_assessment

    rows: dict[Allele, JsonObject] = {}
    with reader.connect() as db:
        db.execute("begin")
        resolver = LocusResolver(db, bounds)
        for allele in dict.fromkeys(alleles):
            chrom, pos, ref, alt = allele
            support = resolver.resolve_locus_genotype(
                *allele,
                reference_fasta=reference_fasta,
                min_depth=min_depth,
                min_genotype_quality=min_genotype_quality,
            )
            row = {
                "variant": {"chrom": chrom, "pos": pos, "ref": ref, "alt": alt},
                **support,
                "evidence_boundaries": _genotype_evidence_boundaries(support),
            }
            rows[allele] = row
            if support.get("coverage_state") == "out_of_scope_for_input":
                continue
            if reader.can_assess_retained_allele:
                if assessment := single_assessment(db, allele, reader.genome_build):
                    row["retained_assessment"] = assessment
            if panels := read_capture.regions(db, chrom, pos, pos + len(ref) - 1, 1, (ref.upper(), alt.upper())):
                row["read_panels"] = panels
            if tracks := genome_tracks.regions(db, chrom, pos, pos, 1):
                row["genome_tracks"] = tracks
    return [rows[key] for key in alleles]


def _genotype_evidence_boundaries(support: dict[str, Any]) -> dict[str, Any]:
    status = support["support_status"]
    accepted = set(support.get("accepted_report_evidence_classes") or [])
    if status == "supported":
        boundary = "This supports sample_observation plus genotype_support_supported evidence."
    elif "reference_inference_or_assay_completeness" in accepted:
        boundary = "This supports narrow reference/absence evidence for the queried locus, with target alternate allele carry status kept separate."
    elif status == "weak":
        boundary = "This is limitation context until stronger sample evidence supports personal interpretation."
    elif status == "unknown":
        boundary = "This is technically incomplete sample context."
    else:
        boundary = "Sample carry evidence is absent; public interpretation remains background evidence."
    return {
        "component": "sample_genotype_support",
        "support_status": status,
        "evidence_boundaries": [
            boundary,
            "Keep public interpretation evidence separate from weak/no-call sample observation evidence.",
            "Store this sample-specific support row in the private evidence DB.",
        ],
    }


def _values(payload: JsonObject, sample_input_ids: list[str]) -> tuple[Any, ...]:
    observation = payload["sample_observation"]
    variant = payload["variant"]
    chrom = str(variant["chrom"]).removeprefix("chr")
    if chrom == "M":
        chrom = "MT"
    ref, alt = normalize_allele(variant["ref"]), normalize_allele(variant["alt"])
    stored = {
        **payload,
        "variant": {**variant, "chrom": chrom, "ref": ref, "alt": alt},
        "sample_input_ids": sample_input_ids,
    }
    return (
        payload["agi_path"],
        chrom,
        variant["pos"],
        ref,
        alt,
        payload["genome_build"],
        payload["support_status"],
        payload["evidence_class"],
        observation.get("genotype"),
        observation.get("zygosity"),
        observation.get("depth"),
        observation.get("genotype_quality"),
        observation.get("filter"),
        json.dumps(stored, sort_keys=True),
        utc_now(),
    )


def record(evidence_db: Path, shared: JsonObject, rows: list[JsonObject], sample_input_ids: list[str]) -> None:
    init_evidence_db(evidence_db)
    with connect_evidence(evidence_db, attach_shared=False) as connection:
        connection.executemany(
            """
            insert into genotype_support (
                agi_path, chrom, pos, ref, alt, genome_build, support_status,
                evidence_class, genotype, zygosity, depth, genotype_quality,
                filter, raw_json, created_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            on conflict (agi_path, chrom, pos, ref, alt, genome_build) do update set
                support_status = excluded.support_status, evidence_class = excluded.evidence_class,
                genotype = excluded.genotype, zygosity = excluded.zygosity, depth = excluded.depth,
                genotype_quality = excluded.genotype_quality, filter = excluded.filter,
                raw_json = excluded.raw_json, created_at = excluded.created_at
            where genotype_support.raw_json != excluded.raw_json
            """,
            (_values({**shared, **row}, sample_input_ids) for row in rows),
        )
        connection.commit()
