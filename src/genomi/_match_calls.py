"""Link exported ClinVar matches to the original indexed sample observations."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing
from itertools import groupby, zip_longest

from .tables import EvidenceTable, GenomeTables, Result, TableError


def match_scope(result: Result) -> tuple[str, str, str] | None:
    # A lifted ClinVar release can be on a different assembly from the sample.
    envelope = result.get("evidence_envelope")
    scope = envelope.get("query_scope") if isinstance(envelope, dict) else None
    if not isinstance(scope, dict):
        return None
    identity = (
        scope.get("agi_id"),
        scope.get("genome_build"),
        result.get("agi_snapshot_id"),
    )
    if not all(isinstance(value, str) and value for value in identity):
        return None
    return identity


def _anchor(match: Result) -> tuple[str, int]:
    if not isinstance(match, dict) or match.get("source_format") not in ("vcf", "gvcf"):
        raise ValueError("Match calls require a single-sample VCF or gVCF.")
    call = match.get("sample_call")
    if (
        not isinstance(call, dict)
        or not {"ref", "alt", "filter", "genotype"} <= call.keys()
    ):
        raise ValueError("A ClinVar match lacks its original sample call.")
    chrom, pos, offset = call.get("chrom"), call.get("pos"), call.get("record_offset")
    if not isinstance(chrom, str) or not chrom or type(pos) is not int or pos < 1:
        raise ValueError("A ClinVar match lacks a native sample coordinate.")
    if type(offset) is not int or offset < 0:
        raise ValueError("A ClinVar match lacks a valid sample record_offset.")
    return chrom, pos


def _observations(group: Result, joined: EvidenceTable) -> dict[int, Result]:
    records = {}
    if not isinstance(group.get("records"), list):
        raise TableError("The site join lacks its indexed records.", joined.result)
    for record in group["records"]:
        offset = record.get("record_offset") if isinstance(record, dict) else None
        if type(offset) is not int or offset < 0 or offset in records:
            raise TableError(
                "The site join needs distinct integer record_offsets.", joined.result
            )
        records[offset] = record
    return records


def _carried(record: Result, alt: str) -> bool:
    # Counts include REF at index zero. Keep every original ALT slot, including
    # gVCF placeholders. Partial genotypes have no resolved counts.
    alts = record.get("alts")
    counts = record.get("allele_counts")
    return (
        isinstance(alts, list)
        and isinstance(counts, list)
        and len(counts) == len(alts) + 1
        and any(
            allele == alt and type(counts[i]) is int and counts[i] > 0
            for i, allele in enumerate(alts, 1)
        )
    )


def _row(
    match: Result, record: Result, joined: EvidenceTable, fields: tuple[str, ...]
) -> Result:
    call = match["sample_call"]
    sample = record.get("sample", {})
    if (
        match["source_format"] != joined.result.get("source_format")
        or any(
            record.get(k) != call[k]
            for k in ("chrom", "pos", "ref", "genotype", "filter")
        )
        or record.get("alts") != call.get("genotype_alts", [call["alt"]])
        or not _carried(record, call["alt"])
        or sample.get("GT") != call["genotype"]
        or (sample.get("FT") or None) != call.get("genotype_filter")
    ):
        raise TableError(
            "The indexed observation disagrees with the matched sample call.",
            joined.result,
        )
    return {
        "match_number": match["match_number"],
        "clinvar_id": match["clinvar"]["clinvar_id"],
        "match_basis": match["match_basis"],
        "locus_issue": match.get("locus_issue"),
        "agi_snapshot_id": joined.result["agi_snapshot_id"],
        "genome_build": joined.result["genome_build"],
        **{k: call[k] for k in ("record_offset", "chrom", "pos", "ref", "alt")},
        "record_alt": ",".join(record["alts"]),
        "gt": record["genotype"],
        "filter": record["filter"],
        **{f"format_{key}": sample.get(key) for key in fields},
    }


def match_rows(
    genome: GenomeTables,
    matches: EvidenceTable,
    scope: tuple[str, str, str],
    fields: tuple[str, ...],
) -> Generator[Result, None, None]:
    agi_id, build, snapshot = scope
    if match_scope(matches.result) != scope or genome.agi_snapshot_id != snapshot:
        raise TableError("The ClinVar genome or snapshot changed.", matches.result)
    if not matches:
        # Verify even a zero-row export without submitting an empty site panel.
        list(matches)
        return

    # Coalesce consecutive loci without keeping the whole selection in memory.
    # A second verified pass preserves repeated matches and the original order.
    sites = (
        {"chrom": chrom, "pos": pos} for (chrom, pos), _ in groupby(matches, _anchor)
    )
    joined = genome.join_sites(sites, genome_build=build, agi_id=agi_id)
    if (
        tuple(
            joined.result.get(k) for k in ("agi_id", "genome_build", "agi_snapshot_id")
        )
        != scope
    ):
        raise TableError(
            "The site join used a different genome, build or snapshot.", joined.result
        )
    with closing(iter(matches)) as selected, closing(iter(joined)) as sites_read:
        for batch, group in zip_longest(groupby(selected, _anchor), sites_read):
            if (
                batch is None
                or group is None
                or batch[0] != (group.get("chrom"), group.get("start"))
            ):
                raise TableError(
                    "The site join lost or reordered a matched coordinate.", joined.result
                )
            records = _observations(group, joined)
            for match in batch[1]:
                record = records.get(match["sample_call"]["record_offset"])
                if record is None:
                    raise TableError(
                        "The matched record_offset is missing from the site join.",
                        joined.result,
                    )
                yield _row(match, record, joined, fields)
