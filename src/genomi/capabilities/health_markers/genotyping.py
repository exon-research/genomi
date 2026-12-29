"""Observe an Active Genome Index genotype at each curated marker.

The effect allele is counted from the allele letters observed at the site,
never from reference/alternate labels, so the count means the same thing on
every genome build and source format.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ...runtime.parameters.observations import DEPTH, GQ
from ...active_genome_index.active_genome_index import ActiveGenomeIndexReader
from ...active_genome_index.genotype_resolver import LocusResolver
from ...active_genome_index.reference_coverage import reference_issue
from ...active_genome_index.observations import called_indices, format_observed_genotype
from ...active_genome_index.phase_sets import Phase, diploid_orientations

JsonObject = dict[str, Any]

GENOTYPE_OBSERVED = "genotype_observed"
LOW_QUALITY_GENOTYPE = "low_quality_genotype"
UNEXPECTED_ALLELES = "unexpected_alleles"
NO_CALL = "no_call"
NOT_COVERED = "not_covered"
CALL_STATES = (GENOTYPE_OBSERVED, LOW_QUALITY_GENOTYPE, UNEXPECTED_ALLELES, NO_CALL, NOT_COVERED)


_PASSING_FILTERS = {None, "", ".", "PASS"}
_APOE_E4_RSID = "rs429358"
_APOE_E2_RSID = "rs7412"


def observe_marker(
    reader: ActiveGenomeIndexReader | LocusResolver,
    record: JsonObject,
    *,
    genome_build: str,
    reference_fasta: Path | None,
) -> JsonObject:
    """Return the call state, observed genotype, and effect-allele copies for one marker.

    ``effect_allele_copies`` is reported only for a diploid genotype made of
    the marker's two curated single-base alleles. Anything else (a third
    allele, an indel record, one allele, a genome on another build or strand)
    is ``unexpected_alleles``. A sequencing call that fails its filter or sits
    under the depth or genotype-quality floor is ``low_quality_genotype``,
    whichever alleles it shows.
    """

    locus = record["locus"][genome_build]
    effect_allele = record["effect_allele"]
    reference_base = locus["ref"]
    non_reference_allele = record["other_allele"] if reference_base == effect_allele else effect_allele
    support = reader.resolve_locus_genotype(
        locus["chrom"],
        locus["pos"],
        reference_base,
        non_reference_allele,
        reference_fasta=reference_fasta,
        min_depth=DEPTH.value(),
        min_genotype_quality=GQ.value(),
        include_phase=record.get("rsid") in {_APOE_E4_RSID, _APOE_E2_RSID},
    )
    site = support["site_observation"]
    source_record = site.get("source_record") or {}
    allele_bases = [str(base).upper() for base in site.get("allele_bases") or []]
    if site.get("site_status") == "reference_block_unresolved":
        # A reference block covers the site but no FASTA resolved its interior
        # base. The curated reference base for this build is that base.
        allele_bases = _reference_block_bases(str(source_record.get("genotype") or ""), reference_base)
    call_source = site.get("record_type")
    if site.get("site_status") == "reference_mismatch":
        return {
            "call_source": call_source, "call_state": UNEXPECTED_ALLELES,
            "expected_reference": reference_base,
            "observed_reference": site.get("reference_base") or source_record.get("ref"),
        }
    if site.get("site_status") == "conflicting_genotypes" and site.get("observed_genotypes"):
        return {"call_source": call_source, "call_state": NO_CALL, "conflicting_genotypes": site["observed_genotypes"]}
    if site.get("site_status") in {"overlapping_variant", "conflicting_calls", "conflicting_genotypes"}:
        return {"call_source": call_source, "call_state": NO_CALL, "limitation": site["site_status"]}
    if not allele_bases:
        if support["support_status"] == "no_call" or site.get("site_status") == "reference_block_unresolved":
            # The source has a record at the site (an array probe, a call) without a genotype.
            return {"call_source": call_source, "call_state": NO_CALL}
        return {"call_state": NOT_COVERED}

    observation: JsonObject = {
        "call_source": call_source,
        "observed_genotype": site.get("observed_genotype")
        or format_observed_genotype(str(source_record.get("genotype") or ""), allele_bases),
    }
    # Only a block's first base is encoded in REF. For an interior site
    # compare the reader's resolved base, never the start of the block.
    observed_reference = site.get("reference_base")
    if call_source != "consumer_array" and source_record.get("pos") == locus["pos"]:
        observed_reference = source_record.get("ref")
    if observed_reference and observed_reference != reference_base:
        return {**observation, "call_state": UNEXPECTED_ALLELES,
                "expected_reference": reference_base, "observed_reference": observed_reference}
    curated_alleles = {effect_allele, record["other_allele"]}
    if len(allele_bases) != 2 or set(allele_bases) - curated_alleles or _has_multi_base_allele(source_record):
        observation["call_state"] = UNEXPECTED_ALLELES
        return observation
    confident = call_source == "consumer_array" or _passes_quality_floor(source_record)
    observation["call_state"] = GENOTYPE_OBSERVED if confident else LOW_QUALITY_GENOTYPE
    observation["effect_allele_copies"] = allele_bases.count(effect_allele)
    if confident and site.get("allele_phases"):
        observation["effect_first_phases"] = [
            phase if allele_bases[0] == effect_allele else phase[::-1] for phase in site["allele_phases"]
        ]
    if call_source != "consumer_array":
        # Include the supporting measurements for both passing and weak calls.
        observation["call_quality"] = {
            key: source_record[key]
            for key in ("filter", "depth", "genotype_quality", "reference_quality_basis")
            if source_record.get(key) is not None
        }
        missing = [key for key in ("depth", "genotype_quality") if source_record.get(key) is None]
        if missing:
            observation["call_quality"]["missing"] = missing
    return observation


def markers_read_from_source_records(
    reader: ActiveGenomeIndexReader, records: list[JsonObject], *, genome_build: str
) -> int:
    """Count markers whose curated alleles appear in a called record at this build's coordinates.

    Reference blocks are left out: they cover every coordinate on any build,
    so only a variant call or array probe carrying a marker's own alleles
    shows that the genome was read at that build's position.
    """

    count = 0
    for record in records:
        observation = observe_marker(reader, record, genome_build=genome_build, reference_fasta=None)
        if "effect_allele_copies" in observation and observation["call_source"] != "reference_block":
            count += 1
    return count


def _reference_block_bases(genotype: str, reference_base: str) -> list[str]:
    return [reference_base] * len(called_indices(genotype, []))


def _has_multi_base_allele(source_record: JsonObject) -> bool:
    """True when the matched record describes an indel or other non-SNV allele."""

    alts = source_record.get("alts") or str(source_record.get("alt") or "").split(",")
    alleles = [str(source_record.get("ref") or ""), *(str(alt) for alt in alts)]
    return any(len(allele) > 1 and not allele.startswith("<") for allele in alleles)


def _passes_quality_floor(source_record: JsonObject) -> bool:
    if source_record.get("genotype_filter") not in _PASSING_FILTERS:
        return False
    if source_record.get("record_kind") == "reference_block":
        return reference_issue(source_record, min_depth=DEPTH.value(), min_genotype_quality=GQ.value()) is None
    depth = source_record.get("depth")
    genotype_quality = source_record.get("genotype_quality")
    return (
        source_record.get("filter") in _PASSING_FILTERS
        and depth is not None and depth >= DEPTH.value()
        and genotype_quality is not None and genotype_quality >= GQ.value()
    )


def _effect_allele_phase(left: list[Phase], right: list[Phase]) -> str | None:
    if not left or not right:
        return None
    # Duplicate rows at one marker describe the same effect copy in every phase set.
    constraints = [(0, i, 0) for i in range(1, len(left))]
    constraints.extend((len(left), len(left) + i, 0) for i in range(1, len(right)))
    groups, flips = diploid_orientations([*left, *right], slot_constraints=constraints)
    if -1 in flips:
        return "conflicting"
    if groups[0] != groups[-1]:
        return None
    return "cis" if flips[0] == flips[-1] else "trans"


def apoe_epsilon_call(observations_by_rsid: dict[str, JsonObject]) -> JsonObject:
    """Derive the APOE ε diplotype from rs429358 and rs7412 genotypes.

    ε4 copies equal the C count at rs429358 and ε2 copies the T count at
    rs7412, assuming the very rare ε1 haplotype (both effect alleles on one
    chromosome) is absent, so the two counts cannot total more than two. Every
    diplotype consistent with the confidently genotyped markers is listed; one
    remaining diplotype is the call.
    """

    e4_copies = confident_copies(observations_by_rsid.get(_APOE_E4_RSID))
    e2_copies = confident_copies(observations_by_rsid.get(_APOE_E2_RSID))
    call: JsonObject = {
        "system": "apoe_epsilon",
        "e4_copies": e4_copies,
        "e2_copies": e2_copies,
        "assumption": "rare_e1_haplotype_absent",
    }
    if e4_copies is None and e2_copies is None:
        call["unresolved_reason"] = "defining_markers_not_genotyped"
        return call
    if e4_copies == e2_copies == 1:
        phase = _effect_allele_phase(
            observations_by_rsid[_APOE_E4_RSID].get("effect_first_phases", []),
            observations_by_rsid[_APOE_E2_RSID].get("effect_first_phases", []),
        )
        if phase:
            call["effect_allele_phase"] = phase
        if phase == "cis":
            return {**call, "unresolved_reason": "genotypes_require_e1_haplotype"}
        if phase == "conflicting":
            return {**call, "unresolved_reason": "conflicting_phase"}
    diplotypes = [
        "/".join(["ε2"] * e2 + ["ε3"] * (2 - e2 - e4) + ["ε4"] * e4)
        for e4 in range(3)
        for e2 in range(3 - e4)
        if e4_copies in (None, e4) and e2_copies in (None, e2)
    ]
    if not diplotypes:
        call["unresolved_reason"] = "genotypes_require_e1_haplotype"
    elif len(diplotypes) == 1:
        call["diplotype"] = diplotypes[0]
    else:
        call["possible_diplotypes"] = diplotypes
        call["unresolved_reason"] = "defining_marker_not_genotyped"
    return call


def confident_copies(observation: JsonObject | None) -> int | None:
    if not observation or observation["call_state"] != GENOTYPE_OBSERVED:
        return None
    return int(observation["effect_allele_copies"])
