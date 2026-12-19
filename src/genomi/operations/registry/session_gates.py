"""What the person's approval for this session lets one operation do.

Two limits can be part of an approval, and both are enforced here, at the one
place every operation is dispatched:

- ``read_targets`` names the genes and variants the genome may be read for.
  A read that names only those targets runs. Every other operation runs as if
  no genome were approved: one that needs the genome is refused, and one that
  can answer from public sources does so without it. The genome's journal
  and the session's own settings stay available.
- ``public_lookups`` holds each operation that contacts a network source
  until the person approves that exact request.
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from ...runtime.context import agi_access
from ...runtime.context.privacy_activity import PUBLIC_LOOKUP_FAILED, PUBLIC_LOOKUP_RUN, record_privacy_event
from .errors import JsonObject, OperationError
from .model import Operation

MAX_GENES = 10
MAX_RSIDS = 100
MAX_ALLELES = 100
_ALLELE_PARAMS = ("chrom", "pos", "ref", "alt")
_BASES = re.compile(r"[ACGTN]{1,200}")
_CHROMOSOMES = frozenset({*(str(number) for number in range(1, 23)), "X", "Y", "MT"})
_LONGEST_CHROMOSOME = 250_000_000
_GENE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_RSID = re.compile(r"rs[0-9]{1,12}", re.IGNORECASE)


@dataclass(frozen=True)
class TargetRead:
    """An operation whose genome read is limited to the genes or variants named in these parameters."""

    gene_params: tuple[str, ...] = ()
    rsid_params: tuple[str, ...] = ()
    reads_allele: bool = False
    other_params: frozenset[str] = frozenset()
    # The most rows one call may ask for, by parameter.
    row_limits: tuple[tuple[str, int], ...] = ()


TARGET_READS: dict[str, TargetRead] = {
    "variant.resolve": TargetRead(
        rsid_params=("rsid",),
        reads_allele=True,
        row_limits=(("limit", 200),),
        other_params=frozenset({
            "genome_build", "include_active_genome_index", "include_fail", "limit", "min_read_depth",
            "min_reference_pairs", "min_reads_per_direction", "min_depth", "min_genotype_quality",
        }),
    ),
    "variant.find_gene_variants": TargetRead(
        gene_params=("genes",),
        row_limits=(("per_gene_limit", 100),),
        other_params=frozenset({"genome_build", "cursor", "per_gene_limit"}),
    ),
}

# These dispatch or report on other operations, which are checked on their own,
# or read a source file the person supplies in the call.
DISPATCHERS = frozenset({"genomi.invoke", "genomi.check_background_job", "genomi.parse_source"})
# These bring an approved index up to the current format so the named targets can be read.
# They return what was rebuilt, never a genotype.
_INDEX_UPKEEP = frozenset({"active_genome_index.migrate", "active_genome_index.build_reference_pass"})
# A path to a genome's stored evidence, given in the call.
_STORED_EVIDENCE_PARAMS = ("matches", "db", "shared_db")
_PERSONAL_ACCESS = ("active_genome_index", "genome_source_file", "explicit_known", "local_private_")
_LOCAL_SOURCES = ("local_", "source_marker_table")


def normalize_read_targets(value: object) -> JsonObject | None:
    """The genes and variants an approval is limited to, or None for the whole genome."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"genes", "rsids", "alleles"}:
        raise OperationError("invalid_params", "read_targets takes genes, rsids and alleles.")
    genes = _named(value.get("genes"), _GENE, "genes", MAX_GENES, str.upper)
    rsids = _named(value.get("rsids"), _RSID, "rsids", MAX_RSIDS, str.lower)
    supplied = value.get("alleles")
    if supplied is not None and not isinstance(supplied, list):
        raise OperationError("invalid_params", "read_targets.alleles is an array of exact alleles.")
    alleles = sorted({_allele(item) for item in supplied or []})
    if len(alleles) > MAX_ALLELES:
        raise OperationError("invalid_params", f"read_targets.alleles names at most {MAX_ALLELES}.")
    if not genes and not rsids and not alleles:
        raise OperationError("invalid_params", "read_targets names at least one gene, rsID or allele.")
    return {
        "genes": genes,
        "rsids": rsids,
        "alleles": [dict(zip(_ALLELE_PARAMS, allele)) for allele in alleles],
    }


def _allele(value: object) -> tuple[str, int, str, str]:
    """One exact allele: chromosome, position, reference and alternate bases."""
    key = _allele_key(value) if isinstance(value, dict) and set(value) == set(_ALLELE_PARAMS) else None
    if key is None:
        raise OperationError("invalid_params", "Each of read_targets.alleles gives chrom, pos, ref and alt.")
    return key


def _allele_key(params: JsonObject) -> tuple[str, int, str, str] | None:
    chrom, pos, ref, alt = (params.get(name) for name in _ALLELE_PARAMS)
    chrom = re.sub(r"^chr", "", str(chrom or "").strip(), flags=re.IGNORECASE).upper()
    chrom = "MT" if chrom == "M" else chrom
    if chrom not in _CHROMOSOMES or isinstance(pos, bool) or not isinstance(pos, int) or not 1 <= pos <= _LONGEST_CHROMOSOME:
        return None
    ref, alt = (str(base or "").strip().upper() for base in (ref, alt))
    if not _BASES.fullmatch(ref) or not _BASES.fullmatch(alt):
        return None
    return chrom, pos, ref, alt


def _named(value: object, pattern: re.Pattern[str], name: str, most: int, fold) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and pattern.fullmatch(item.strip()) for item in value):
        raise OperationError("invalid_params", f"read_targets.{name} is an array of {name}.")
    named = sorted({fold(item.strip()) for item in value})
    if len(named) > most:
        raise OperationError("invalid_params", f"read_targets.{name} names at most {most}.")
    return named


def reads_personal_data(operation: Operation) -> bool:
    return operation.area != "journal" and any(
        access.startswith(_PERSONAL_ACCESS) for access in operation.data_access
    )


# Operations that reach one of their sources per call, with the parameter that names it.
_SOURCE_NAMED_BY = {"research.fetch_source_records": "source"}


def network_sources(operation: Operation, params: JsonObject | None = None) -> list[str]:
    sources = [source for source in operation.external_io if not source.startswith(_LOCAL_SOURCES)]
    named = (params or {}).get(_SOURCE_NAMED_BY.get(operation.name, ""))
    if isinstance(named, str) and f"{named}_api" in sources:
        return [f"{named}_api"]
    return sources


def _within_targets(operation: Operation, params: JsonObject, targets: JsonObject) -> bool:
    declared = TARGET_READS.get(operation.name)
    if declared is None:
        return False
    named = False
    for names, approved, fold in (
        (declared.gene_params, targets["genes"], str.upper),
        (declared.rsid_params, targets["rsids"], str.lower),
    ):
        for name in names:
            supplied = params.get(name)
            values = supplied if isinstance(supplied, list) else [] if supplied in (None, "") else [supplied]
            if not all(isinstance(item, str) and fold(item.strip()) in approved for item in values):
                return False
            named = named or bool(values)
    allowed = {*declared.gene_params, *declared.rsid_params, *declared.other_params}
    if declared.reads_allele and any(params.get(name) not in (None, "") for name in _ALLELE_PARAMS):
        approved_alleles = {tuple(allele[name] for name in _ALLELE_PARAMS) for allele in targets["alleles"]}
        if _allele_key(params) not in approved_alleles:
            return False
        named = True
        allowed.update(_ALLELE_PARAMS)
    for name, most in declared.row_limits:
        requested = params.get(name)
        if requested is not None and (isinstance(requested, bool) or not isinstance(requested, int) or not 1 <= requested <= most):
            return False
    return named and all(value in (None, "") or name in allowed for name, value in params.items())


def _names_no_target(operation: Operation, params: JsonObject) -> bool:
    declared = TARGET_READS.get(operation.name)
    return declared is not None and not any(
        params.get(name) not in (None, "", []) for name in (*declared.gene_params, *declared.rsid_params, *_ALLELE_PARAMS)
    ) and all(value in (None, "", []) or name in declared.other_params for name, value in params.items())


@contextmanager
def approved_reads(operation: Operation, params: JsonObject) -> Iterator[JsonObject | None]:
    """Run one operation under the session's read targets. Yields them when the genome is withheld."""
    targets = agi_access.session_read_targets()
    if (
        not targets
        or operation.name in DISPATCHERS
        or operation.area == "journal"
        or operation.privacy_scope == "metadata_only"
    ):
        yield None
        return
    if operation.name in _INDEX_UPKEEP or _within_targets(operation, params, targets):
        with agi_access.genome_available():
            yield None
        return
    stored_evidence = any(params.get(name) for name in _STORED_EVIDENCE_PARAMS)
    # A call that names no target at all is answered by the operation's own check of its parameters.
    if stored_evidence or ("active_genome_index" in operation.data_access and not _names_no_target(operation, params)):
        raise outside_read_targets(targets)
    # Every other operation runs without the genome, whatever it declares.
    try:
        with agi_access.genome_withheld():
            yield targets if reads_personal_data(operation) else None
    except agi_access.AgiApprovalRequired as exc:
        raise outside_read_targets(targets) from exc
    except OperationError as exc:
        if exc.code == "active_genome_index_approval_required":
            raise outside_read_targets(targets) from exc
        raise


def outside_read_targets(targets: JsonObject) -> OperationError:
    return OperationError(
        "outside_approved_read_targets",
        "This session's approval covers genome reads for the named genes and variants only.",
        details={
            "read_targets": targets,
            "operations_within_read_targets": sorted(TARGET_READS),
            "next_actions": [{
                "action": "ask_user_to_widen_session_approval",
                "operation": "active_genome_index.approve_access",
            }],
        },
    )


_OUTCOME = re.compile(r"[a-z][a-z0-9_]{0,63}")


@contextmanager
def public_lookup(operation: Operation, params: JsonObject) -> Iterator[None]:
    """Hold a network lookup until the person has approved this exact request, and list the one that runs."""
    sources = network_sources(operation, params)
    if not sources:
        yield
        return
    request = {"operation": operation.name, "params": params, "sources": sources}
    request_sha256 = hashlib.sha256(
        json.dumps(request, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    held = agi_access.confirms_public_lookups()
    if held and not agi_access.take_public_lookup_approval(request_sha256, request):
        raise OperationError(
            "public_lookup_approval_required",
            "This session sends each public lookup only after the person approves that request.",
            details={
                "public_lookup": {**request, "request_sha256": request_sha256},
                "next_actions": [{
                    "action": "ask_user_to_approve_this_public_lookup",
                    "operation": "active_genome_index.approve_access",
                    "params": {"approved_by_user": True, "public_lookup_request_sha256": request_sha256},
                }],
            },
        )
    # Listed before the handler runs: a lookup cut short after it was sent is still listed.
    record_privacy_event(
        PUBLIC_LOOKUP_RUN, operation=operation.name, sources=sources, approval="this_request" if held else "not_required",
    )
    try:
        yield
    except OperationError as exc:
        record_privacy_event(
            PUBLIC_LOOKUP_FAILED, operation=operation.name, outcome=exc.code if _OUTCOME.fullmatch(exc.code) else "refused",
        )
        raise
    except BaseException:
        record_privacy_event(PUBLIC_LOOKUP_FAILED, operation=operation.name, outcome="failed")
        raise
