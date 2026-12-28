from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from .coordinates import chromosome_key

if TYPE_CHECKING:
    from .runtime.liftover import LiftOver


MATCH_BASIS_EXACT_ALLELE = "exact_allele"
MATCH_BASIS_MULTIALLELIC_ALT = "multiallelic_alt"
MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE = "consumer_array_allele_inference"
MATCH_BASIS_LIFTOVER_EXACT_ALLELE = "liftover_exact_allele"
MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT = "liftover_multiallelic_alt"
MATCH_BASIS_TRIMMED_SAMPLE = "trimmed_sample_allele"
MATCH_BASIS_VALUES = {
    MATCH_BASIS_TRIMMED_SAMPLE,
    MATCH_BASIS_EXACT_ALLELE,
    MATCH_BASIS_MULTIALLELIC_ALT,
    MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    MATCH_BASIS_LIFTOVER_EXACT_ALLELE,
    MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT,
}


_COMPLEMENT = str.maketrans("ACGT", "TGCA")


@dataclass(frozen=True, slots=True)
class ClinVarLifters:
    forward: LiftOver
    reverse: LiftOver

    def __post_init__(self) -> None:
        self.forward.require_inverse(self.reverse)

    @classmethod
    def for_builds(cls, source: str, target: str) -> ClinVarLifters:
        from .runtime.liftover import get_liftover

        return cls(get_liftover(source, target), get_liftover(target, source))

    @property
    def digests(self) -> dict[str, str]:
        return {"forward": self.forward.chain_sha256, "reverse": self.reverse.chain_sha256}

    def reciprocal_span(self, chrom: str, pos: int, length: int) -> tuple[str, int, str] | None:
        """Require a unique alignment in both directions across the entire probe."""
        span = self.forward.lift_span(chrom, pos, length)
        if span is None:
            return None
        target, left, strand = span
        # Distinct sample loci may share a unique forward destination. Check
        # the target's full span, including the far flank of a forward indel.
        restored = self.reverse.lift_span(target, left, length)
        if (
            restored is None
            or restored[1:] != (pos, strand)
            or chromosome_key(restored[0]) != chromosome_key(chrom)
        ):
            return None
        return span


class LiftedProbe(NamedTuple):
    chrom: str
    pos: int
    strand: str
    ref: str | None
    alt: str


def lift_probe(
    lifter: ClinVarLifters, chrom: str, pos: int, ref: str | None, alt: str, *, array: bool = False,
) -> LiftedProbe | None:
    """Build a target lookup key, keeping the sample call in its native assembly.

    Indels need a mapped base on the far side of the edit as well as
    the VCF anchor. Reverse indels need new padding from the target
    reference. Arrays lack the sequence context to reorient the call.
    """
    if not alt or alt.strip("ACGT"):
        return None
    if array:
        if len(alt) != 1:
            return None
        span = lifter.reciprocal_span(chrom, pos, 1)
        return LiftedProbe(*span, None, alt) if span and span[2] == "+" else None
    if not ref or ref.strip("ACGT"):
        return None
    indel = len(ref) != len(alt)
    span = lifter.reciprocal_span(chrom, pos, len(ref) + int(indel))
    if span is None:
        return None
    if span[2] == "-":
        if indel:
            return None
        ref = ref.translate(_COMPLEMENT)[::-1]
        alt = alt.translate(_COMPLEMENT)[::-1]
    return LiftedProbe(*span, ref, alt)


def match_basis_for_sample_mode(sample_mode: str, *, cross_build: bool = False) -> str:
    """Return the public ClinVar provenance basis for an AGI-staged sample mode."""

    if sample_mode not in {
        MATCH_BASIS_EXACT_ALLELE,
        MATCH_BASIS_MULTIALLELIC_ALT,
        MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE,
    }:
        raise ValueError(f"unknown ClinVar sample match mode: {sample_mode}")
    if not cross_build:
        return sample_mode
    if sample_mode == MATCH_BASIS_EXACT_ALLELE:
        return MATCH_BASIS_LIFTOVER_EXACT_ALLELE
    if sample_mode == MATCH_BASIS_MULTIALLELIC_ALT:
        return MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT
    return sample_mode


def match_basis_sql_expression(sample_mode_expression: str, *, cross_build: bool = False) -> str:
    """SQL expression equivalent of :func:`match_basis_for_sample_mode`."""

    if not cross_build:
        return sample_mode_expression
    return f"""
        case {sample_mode_expression}
            when '{MATCH_BASIS_EXACT_ALLELE}' then '{MATCH_BASIS_LIFTOVER_EXACT_ALLELE}'
            when '{MATCH_BASIS_MULTIALLELIC_ALT}' then '{MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT}'
            else {sample_mode_expression}
        end
    """


def evidence_scope_for_match_basis(match_basis: str) -> str:
    if match_basis == MATCH_BASIS_TRIMMED_SAMPLE:
        return "sample_allele_without_shared_padding"
    if match_basis == MATCH_BASIS_CONSUMER_ARRAY_ALLELE_INFERENCE:
        return "consumer_array_inferred_allele"
    if match_basis.startswith("liftover_"):
        return "liftover_sample_allele"
    if match_basis in {MATCH_BASIS_MULTIALLELIC_ALT, MATCH_BASIS_LIFTOVER_MULTIALLELIC_ALT}:
        return "selected_alternate_allele"
    return "sample_allele"
