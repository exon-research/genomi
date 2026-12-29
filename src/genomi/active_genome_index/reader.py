"""The single sanctioned way to *read* Active Genome Index data.

Every capability that needs per-sample genome rows goes through an ``ActiveGenomeIndexReader``
instead of opening the SQLite index itself. The reader is bound to one resolved
index path, wraps the ``_agi_query`` helpers and ``connect_existing_readonly``,
and exposes the *parse state* so a caller can tell what is still building (a
two-phase gVCF parse is ``variants_ready`` — every variant is queryable — while
its reference-block tail is still being appended in the background).

This module is pure data layer: it performs the *readiness* gate but knows
nothing about session authorization. The authorization gate lives one layer up
in ``genomi.operations.registry.agi_access``, which resolves + authorizes a run and
then hands back an ``ActiveGenomeIndexReader`` built here. Keeping auth out of this module
preserves the ``active_genome_index`` package's independence from the runtime
and operations layers (no circular imports).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import re
from dataclasses import dataclass, field
from enum import Enum
from functools import cached_property
from pathlib import Path
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from ..clinvar_match_model import ClinVarLifters

from .agi_bounds import read_agi_bounds
from .agi_phase import PhaseSources
from .coordinate_build import ContigBounds, require_agi_build
from .primary_reference import PrimaryReference, ReferenceSequenceError
from .reference_quality import block_policy
from ._agi_query import coverage_query, query_variant, read_anchors, read_interval_variants, read_region
from ._agi_readiness import (
    REFERENCE_PENDING_NOTE,
    active_genome_index_summary,
    active_genome_index_readiness,
    ensure_active_genome_index_complete,
)
from ._agi_schema import connect_existing_readonly, read_header_from_active_genome_index
from .event_masks import EventMasks
from .filtering import passing_call_sql
from .dosage import dosage_for_variants as _dosage_for_variants
from .genotype_resolver import LocusResolver
from .site_lookup import SiteLookup
from .site_calls import classify_reference_intervals as _classify_reference_intervals
from .site_calls import callset_scope as _callset_scope
from .site_calls import classify_site_calls as _classify_site_calls
from . import read_scope
from .revisions import require_same_revision, revision_fingerprint, verify_immutable_agi_revision

JsonObject = dict[str, Any]

_SQLITE_ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class CappedCallset(ValueError):
    def __init__(self, limit: int):
        self.limit = limit
        super().__init__("Personal findings require an uncapped parse.")


class MultipleSamples(ValueError):
    """The callset cannot be interpreted as one individual's observations."""

    def __init__(self, count: int):
        self.count = count
        super().__init__("Personal findings require a single sample.")


class RegionRecordLimit(ValueError):
    """A set of intervals cannot be returned completely within its row budget."""

    def __init__(self, region_index: int, limit: int):
        self.region_index = region_index
        super().__init__(f"Region {region_index + 1} exceeds the {limit} total records. Split or narrow the regions.")


class ActiveGenomeIndexNeed(Enum):
    """The class of AGI data a caller needs — governs the readiness gate and
    whether a result is stamped ``reference_pending``.

    - ``NONE``: the caller reads no AGI rows (it may only need the resolved
      paths / approval). No readiness gate.
    - ``VARIANT``: the variant interpretation surface (rsID, gene, region,
      exact-allele, ClinVar). Final at ``variants_ready`` — never stamped
      ``reference_pending``.
    - ``REFERENCE``: a reference-dependent read (coverage, callability,
      genotype-support, callset-QC, reference-block stats). Usable at
      ``completed`` and *degraded* at ``variants_ready`` — a negative/empty
      answer there is provisional, so the caller's result is stamped
      ``reference_pending`` until the reference-block tail lands.
    """

    NONE = "none"
    VARIANT = "variant"
    REFERENCE = "reference"


@dataclass(frozen=True)
class ActiveGenomeIndexReader:
    """A readiness-gated, parse-state-aware view of one Active Genome Index.

    The only place capability code opens the AGI SQLite. Construct via
    :func:`open_reader` (or the authorizing ``agi_access.open_agi`` wrapper) —
    never instantiate against an ungated path.
    """

    agi_path: Path
    need: ActiveGenomeIndexNeed
    readiness: JsonObject = field(default_factory=dict)
    genome_build: str | None = None
    verified_artifact_sha256: str | None = None
    verified_snapshot_id: str | None = None
    _verified_file: tuple[int, ...] | None = field(default=None, repr=False)

    # --- parse-state identification -------------------------------------
    @property
    def complete(self) -> bool:
        """The whole index is built (every variant *and* the reference tail)."""
        return bool(self.readiness.get("complete"))

    @property
    def variants_ready(self) -> bool:
        """Every variant is queryable. The reference-block tail may still be
        appending (a two-phase gVCF parse), in which case ``complete`` is
        False and ``reference_pending`` is True."""
        return bool(self.readiness.get("variants_ready")) or self.complete

    @property
    def reference_pending(self) -> bool:
        """``variants_ready`` but the reference-block tail is still being
        appended (Phase B). Reference-dependent answers are provisional."""
        return bool(self.readiness.get("variants_ready")) and not self.complete

    def parse_state(self) -> JsonObject:
        """A compact summary of what is built vs. still parsing — surfaced so a
        host can tell a final negative from a provisional one."""
        state: JsonObject = {
            "status": self.readiness.get("status"),
            "complete": self.complete,
            "variants_ready": self.variants_ready,
            "reference_pending": self.reference_pending,
        }
        if self.reference_pending:
            state["note"] = REFERENCE_PENDING_NOTE
        return state

    # --- data access (the ONLY AGI read path) --------------------------
    def summary(self) -> JsonObject:
        self.ensure_ready()
        return active_genome_index_summary(self.agi_path)

    def agi_member_sources(self) -> list[JsonObject]:
        """Return the private, ordered input identities for an authorized group."""
        with self.connect() as db:
            if not db.execute("select 1 from sqlite_master where type='table' and name='agi_members'").fetchone():
                return []
            has_identity = db.execute(
                "select 1 from sqlite_master where type='table' and name='agi_member_identity'"
            ).fetchone()
            pairs = dict(db.execute("select member,pair_key from agi_member_identity")) if has_identity else {}
            return [{"member": i, "role": role, "format": fmt, "digest": digest, "pair": pairs.get(i)}
                    for i, role, fmt, digest in db.execute(
                        "select member,role,format,digest from agi_members order by member"
                    )]

    def read_panels(self, targets: set[tuple[str, int, str, str]]):
        """Exact, build-local allele keys only. No combining votes across lanes."""
        from .read_capture import alleles
        with self.connect() as db:
            return alleles(db, targets)

    def retained_assessments(
        self, alleles: Sequence[tuple[str, int, str, str]], *, compare: bool = False
    ) -> dict[tuple[str, int, str, str], JsonObject]:
        """Assess matching retained observations without changing source genotypes."""
        from .retained_review import assessments
        if not self.complete:
            return {}
        self.for_personal_evidence()
        with self.connect() as db:
            return assessments(db, alleles, self.genome_build, compare=compare)

    def long_deletion_assessments(
        self, alleles: Sequence[tuple[str, int, str, str]]
    ) -> dict[tuple[str, int, str, str], JsonObject]:
        """Compare complete deletion spans with indexed events and depth tracks."""
        from .retained_review import deletion_assessments
        if not self.complete:
            return {}
        self.for_personal_evidence()
        with self.connect() as db:
            return deletion_assessments(db, alleles)

    def site_depths(self, sites: Sequence[tuple[str, int]]) -> list[JsonObject]:
        """One measured point per requested start, only with an unambiguous track."""
        from .site_depth import measure
        if not self.complete or not sites:
            return []
        self.for_personal_evidence()
        with self.connect() as db:
            return measure(db, sites)

    @property
    def can_assess_retained_allele(self) -> bool:
        # Retained reads cannot be attributed to an individual in a multi-sample file.
        return (self.complete and self.readiness.get("agi_sample_count", 1) <= 1
                and self.readiness.get("agi_record_limit") is None)

    def retained_allele_assessment(self, chrom: str, pos: int, ref: str, alt: str) -> JsonObject | None:
        from .retained_review import single_assessment
        if not self.can_assess_retained_allele:
            return None
        with self.connect() as db:
            return single_assessment(db, (chrom, pos, ref, alt), self.genome_build)

    def allele_read_evidence(self, chrom: str, pos: int, ref: str, alt: str) -> list[JsonObject]:
        from .read_capture import regions
        with self.connect() as db:
            return regions(db, chrom, pos, pos + len(ref) - 1, 1, (ref.upper(), alt.upper()))

    def position_evidence(self, chrom: str, pos: int) -> list[JsonObject]:
        from . import genome_tracks
        with self.connect() as db:
            return genome_tracks.regions(db, chrom, pos, pos, 1)

    def inspect_captured_reads(self, member: int, region: str, limit: int) -> JsonObject | None:
        from .read_capture import inspect
        with self.connect() as db:
            from . import genome_tracks
            captured = None if region == "unmapped" else inspect(db, member, region, limit)
            extra = genome_tracks.inspect(db, member, region, limit)
            if captured and captured["coverage_state"] != "out_of_scope_for_input":
                if "repeat" in captured["panel"]:
                    from .repeat_review import review
                    captured["repeat_review"] = review(db, captured["panel"])
                if extra and extra["examples"]:
                    captured["exceptional_reads"] = extra
                return captured
            if captured and not (extra and extra["examples"]):
                return captured
            return extra

    def retained_evidence(self) -> JsonObject:
        """Cheap inventory for a completed import. Do not scan all WGS records."""
        with self.connect() as db:
            from .read_capture import summaries
            from . import genome_tracks
            reports = genome_tracks.summaries(db)
            panels = summaries(db)
            tables = {row[0] for row in db.execute("select name from sqlite_master where type='table'")}
            stats = {key: int(n) for key, n in db.execute("select key,value from stats")}
            ref = db.execute("select value from metadata where key='include_reference'").fetchone()
            calls = bool(stats.get("total_records"))
            includes_reference = not ref or json.loads(ref[0]) is not False
            return {
                **({"genome_tracks": reports} if reports else {}),
                **({"read_panels": panels} if panels else {}),
                "call_records": calls if includes_reference else bool(stats.get("variant_records")),
                "reference_blocks": includes_reference and bool(stats.get("reference_records")),
                "no_calls": includes_reference and bool(stats.get("no_call_records")),
                **{name: table in tables and bool(db.execute(f"select 1 from {table} limit 1").fetchone())
                   for name, table in (("structural_observations", "agi_events"),
                                       ("fragment_depth", "agi_depth_blocks"),
                                       ("supplemental_calls", "agi_supplement"))},
            }

    def verify_integrity(self, agi_member_digests: Sequence[str]) -> JsonObject:
        """Verify the immutable file and its internal record and member counts."""
        from .integrity import verify_evidence
        if not self.verified_artifact_sha256 or not self.verified_snapshot_id:
            raise ValueError("registered_snapshot_required")
        with self.connect() as db:
            data = verify_evidence(db, agi_member_digests)
        return {**data, "agi_snapshot_bytes": self.agi_path.stat().st_size}

    def multi_evidence(self, chrom=None, start=None, end=None, *, limit=100) -> JsonObject:
        """Read member provenance, structural observations and measured depth."""
        from .multi_evidence import tracks
        with self.connect() as connection:
            return tracks(connection, chrom, start, end, limit=limit)

    def query_rsid(self, rsid: str, *, limit: int = 50, pass_only: bool = False) -> list[dict[str, Any]]:
        return self.query_anchors([rsid], limit=limit, pass_only=pass_only)[0]

    def query_anchors(
        self, targets: Sequence[str | tuple[str, int]], *, limit: int = 50, pass_only: bool = False
    ) -> list[list[JsonObject]]:
        """Read exact rsIDs or (chromosome, position) anchors in order, with a per-target limit.

        Use query_region for overlapping records and resolve_locus_genotype for
        allele support. Empty anchor lists do not establish reference calls.
        """
        with self.connect() as connection:
            return read_anchors(connection, targets, limit=limit, pass_only=pass_only)

    def query_interval_variants(
        self, intervals: Sequence[tuple[str, int, int]], *, skip: int, limit: int
    ) -> list[JsonObject]:
        """Retrieve a stable page across overlapping intervals, including spanning calls."""
        with self.connect() as connection:
            return read_interval_variants(connection, intervals, skip=skip, limit=limit)

    def query_variant(
        self, chrom: str, pos: int, ref: str, alt: str, *, limit: int = 50, pass_only: bool = False
    ) -> list[dict[str, Any]]:
        self.ensure_ready()
        return query_variant(
            self.agi_path, chrom, pos, ref, alt, limit=limit, pass_only=pass_only
        )

    def query_region(
        self,
        chrom: str,
        start: int,
        end: int,
        *,
        variants_only: bool = False,
        pass_only: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self.query_regions(
            [(chrom, start, end)], variants_only=variants_only, pass_only=pass_only, limit=limit
        )[0]

    @contextlib.contextmanager
    def site_lookup(self) -> Iterator[SiteLookup]:
        """Reuse a single verified connection for a stream of unfiltered intervals."""
        with self.for_personal_evidence().connect() as connection:
            yield SiteLookup(connection)

    def query_regions(
        self,
        intervals: Sequence[tuple[str, int, int]],
        *,
        variants_only: bool = False,
        pass_only: bool = False,
        limit: int = 200,
        complete_within: int | None = None,
    ) -> list[list[JsonObject]]:
        """Apply a per-region limit or require complete results within a shared budget."""
        with self.connect() as connection:
            sequencing_blocks = block_policy(connection)
            groups = []
            remaining = complete_within
            for i, (chrom, start, end) in enumerate(intervals):
                rows = read_region(
                    connection, chrom, start, end, variants_only=variants_only, pass_only=pass_only,
                    limit=limit if remaining is None else remaining + 1, sequencing_blocks=sequencing_blocks,
                )
                if remaining is not None:
                    if len(rows) > remaining:
                        raise RegionRecordLimit(i, complete_within)
                    remaining -= len(rows)
                groups.append(rows)
            return groups

    def coverage(self, chrom: str, start: int, end: int, *, limit: int = 200) -> dict[str, Any]:
        self.ensure_ready()
        return coverage_query(self.agi_path, chrom, start, end, limit=limit, bounds=self.contig_bounds)

    def iter_pass_variant_rsid_batches(self, *, batch_size: int) -> Iterator[dict[str, list[dict[str, Any]]]]:
        sample_by_rsid: dict[str, list[dict[str, Any]]] = {}
        with self.connect() as connection:
            for row in connection.execute(
                f"""
                select chrom, pos, rsid, ref, alt, filter, genotype, depth, genotype_quality
                from records
                where rsid is not null
                  and (rsid glob 'rs*' or instr(rsid, ';rs') > 0)
                  and is_variant = 1
                  and {passing_call_sql(connection)}
                order by rsid, chrom_sort, pos
                """
            ):
                for rsid in dict.fromkeys(str(row["rsid"]).split(";")):
                    if rsid.startswith("rs"):
                        sample_by_rsid.setdefault(rsid, []).append(dict(row))
                        if len(sample_by_rsid) >= batch_size:
                            yield sample_by_rsid
                            sample_by_rsid = {}
        if sample_by_rsid:
            yield sample_by_rsid

    def header(self) -> Any:
        with self.connect() as connection:
            return read_header_from_active_genome_index(connection)

    @cached_property
    def contig_bounds(self) -> ContigBounds:
        """Share retained coordinate limits across reads of this snapshot."""
        with self.connect() as connection:
            return read_agi_bounds(connection, self.genome_build)[1]

    @cached_property
    def phase_sources(self) -> PhaseSources:
        """Bind phase declarations to retained members once per snapshot."""
        with self.connect() as connection:
            return PhaseSources.read(connection)

    def preflight_records(self, *, limit: int) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    f"""
                    select chrom, ref, alt, filter, is_variant, format, genotype, depth, genotype_quality,
                           ({passing_call_sql(connection)}) as is_passing_call
                    from records
                    order by chrom_sort, pos, offset, sample_index
                    limit ?
                    """,
                    (limit,),
                ).fetchall()
            ]

    def canonical_vcf_path(self) -> Path | None:
        """Return the AGI-owned canonical VCF artifact when this index has one."""
        with self.connect() as connection:
            row = connection.execute("select value from metadata where key = 'vcf_path'").fetchone()
        if row is None or row["value"] in (None, ""):
            return None
        raw_value = str(row["value"])
        try:
            decoded = json.loads(raw_value)
        except json.JSONDecodeError:
            decoded = raw_value
        path = Path(str(decoded))
        return path if path.exists() else None

    def attach_to(self, connection: sqlite3.Connection, alias: str) -> None:
        """Attach this AGI to an existing SQLite connection for set-based joins."""
        self.ensure_ready()
        if not _SQLITE_ALIAS_RE.fullmatch(alias):
            raise ValueError(f"invalid SQLite alias for Active Genome Index attachment: {alias!r}")
        connection.execute(f"attach database ? as {alias}", (str(self.agi_path),))

    def stage_clinvar_match_records(self, connection: sqlite3.Connection) -> JsonObject:
        """Bind lazy AGI projections to a dedicated, short-lived evidence connection."""
        from .clinvar import stage_clinvar_match_records

        return stage_clinvar_match_records(self, connection)

    def clinvar_match_records_cte_sql(
        self,
        *,
        pass_only: bool,
        max_records: int | None,
        cross_build: bool = False,
    ) -> str:
        """Return the AGI-owned ClinVar selected-record CTE for staged rows."""
        from .clinvar import selected_clinvar_match_records_cte_sql

        return selected_clinvar_match_records_cte_sql(
            pass_only=pass_only,
            max_records=max_records,
            cross_build=cross_build,
        )

    def clinvar_match_counts(
        self,
        connection: sqlite3.Connection,
        *,
        pass_only: bool,
        max_records: int | None,
    ) -> tuple[int, int, int]:
        """Count scanned records, excluded calls and carried probes in the selected window."""
        from .clinvar import clinvar_match_counts

        return clinvar_match_counts(
            connection,
            pass_only=pass_only,
            max_records=max_records,
        )

    def staged_clinvar_chromosomes(self, connection: sqlite3.Connection, *, cross_build: bool) -> list[str]:
        """Identify chromosome spellings in the selected build's staged loci."""
        from .clinvar import staged_clinvar_chromosomes

        return staged_clinvar_chromosomes(connection, cross_build=cross_build)

    def populate_lifted_clinvar_match_records_table(
        self,
        connection: sqlite3.Connection,
        *,
        lifter: ClinVarLifters,
        pass_only: bool,
        max_records: int | None,
    ) -> tuple[int, int]:
        """Lift staged AGI ClinVar rows into the cache build inside the caller connection."""
        from .clinvar import populate_lifted_clinvar_match_records_table

        return populate_lifted_clinvar_match_records_table(
            connection,
            lifter=lifter,
            pass_only=pass_only,
            max_records=max_records,
        )

    def dosage_for_variants(
        self,
        variants: list[dict[str, Any]],
        *,
        skip_ambiguous_palindromic: bool = True,
        reference: PrimaryReference | None = None,
    ) -> list[dict[str, Any]]:
        """Return per-variant dosages from retained observations.

        Reconciled calls retain the other contributing rows in
        additional_call_records, alongside the selected row's original GT.
        For an interior reference call, additional_reference_records on the
        returned record identifies any other retained blocks needed to cover
        the supplied REF. A retained block can combine adjacent raw rows.
        Literal checks cover retained bases only. Beyond them the sequence
        depends on the supplied reference, never an END field alone.
        """
        if reference:
            if not self.genome_build or self.genome_build == "auto":
                raise ReferenceSequenceError("FASTA resolution requires a known active genome assembly.")
            require_agi_build(reference.build, self.genome_build)
        with self.connect() as connection:
            connection.execute("begin")
            return _dosage_for_variants(
                connection,
                variants,
                bounds=self.contig_bounds,
                skip_ambiguous_palindromic=skip_ambiguous_palindromic, reference=reference,
            )

    @contextlib.contextmanager
    def locus_genotypes(self) -> Iterator[LocusResolver]:
        """Resolve a panel on one connection without retaining results between operations."""
        if self.need is ActiveGenomeIndexNeed.NONE:
            ensure_active_genome_index_complete(self.agi_path)
        with self.connect() as connection:
            connection.execute("begin")
            yield LocusResolver(connection, self.contig_bounds)

    def resolve_locus_genotype(
        self,
        chrom: str,
        pos: int,
        ref: str,
        alt: str,
        *,
        reference_fasta: str | Path | None = None,
        min_depth: int = 10,
        min_genotype_quality: int = 20,
        include_phase: bool = False,
    ) -> dict[str, Any]:
        """Return AGI-owned support semantics for one target allele."""
        with self.locus_genotypes() as resolver:
            return resolver.resolve_locus_genotype(
                chrom, pos, ref, alt,
                reference_fasta=reference_fasta,
                min_depth=min_depth,
                min_genotype_quality=min_genotype_quality,
                include_phase=include_phase,
            )

    def event_masks_for_intervals(self, intervals: Sequence[tuple[str, int, int]]) -> list[str | None]:
        """Check combined-source conflicts and event overlaps in interval order."""
        with self.connect() as connection:
            masks = EventMasks(connection)
            return [masks.reason(*span) for span in intervals]

    def classify_site_calls(
        self,
        sites: Sequence[tuple[str, int]],
        *,
        min_depth: int = 10,
        min_genotype_quality: int = 20,
        min_block_depth: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return, per ``(chrom, pos)``, whether this index holds a call over the position."""
        with self.connect() as connection:
            return _classify_site_calls(
                connection,
                sites,
                bounds=self.contig_bounds,
                min_depth=min_depth, min_block_depth=min_block_depth,
                min_genotype_quality=min_genotype_quality,
            )

    def classify_reference_intervals(
        self,
        intervals: Sequence[tuple[str, int, int]],
        *,
        min_depth: int = 10,
        min_genotype_quality: int = 20,
        min_block_depth: int | None = None,
    ) -> list[JsonObject]:
        """Assess whole closed spans for reference inference in input order."""
        with self.connect() as connection:
            return _classify_reference_intervals(
                connection, intervals, bounds=self.contig_bounds, min_depth=min_depth, min_block_depth=min_block_depth,
                min_genotype_quality=min_genotype_quality,
            )

    def callset_scope(self) -> str:
        """Which positions this index can speak for; one of ``site_calls.CALLSET_SCOPES``."""
        with self.connect() as connection:
            return _callset_scope(connection)

    def agi_origin_snapshot_id(self) -> str | None:
        """Return ``agi_origin_snapshot_id`` if this index was restored from a portable backup/transfer."""
        from .snv_observations import read_agi_origin_snapshot_id

        with self.connect() as connection:
            return read_agi_origin_snapshot_id(connection)

    def iter_observed_snv_alleles_by_chrom(
        self,
        *,
        chromosomes: set[str] | None = None,
        audit: Any = None,
    ) -> Iterator[tuple[str, dict[tuple[int, str, str], Any]]]:
        """Stream carried SNV alleles by canonical nuclear chromosome for one uncapped genome."""
        from .snv_observations import iter_observed_snv_alleles_by_chrom

        self.for_personal_evidence()
        with self.connect() as connection:
            yield from iter_observed_snv_alleles_by_chrom(
                connection,
                chromosomes=chromosomes,
                audit=audit,
            )

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A read-only connection for bespoke SQL (PRS dosage, ancestry overlap,
        reference-block stats).

        The readiness gate is enforced *here*, lazily, at the moment data is
        actually read — not eagerly when the reader is built. That lets a
        capability run its cheap public prerequisite checks first (panel
        installed? score imported?) and only pay the readiness gate when it
        truly needs the index. For ``VARIANT``/``REFERENCE`` this raises the
        lifecycle / ``ActiveGenomeIndexIncomplete`` exceptions that
        ``call_operation`` maps to structured envelopes; ``NONE`` skips the gate
        (build-on-demand callers manage their own index lifecycle)."""
        self.ensure_ready()
        connection = connect_existing_readonly(self.agi_path)
        try:
            if self._verified_file is not None:
                require_same_revision(self.agi_path, self._verified_file)
            yield connection
        finally:
            connection.close()

    def for_personal_evidence(self) -> ActiveGenomeIndexReader:
        count = self.readiness.get("agi_sample_count", 1)
        if count > 1:
            raise MultipleSamples(count)
        if self.readiness.get("agi_record_limit") is not None:
            raise CappedCallset(self.readiness["agi_record_limit"])
        return self

    def ensure_ready(self) -> None:
        """Apply this reader's readiness gate without opening a connection.

        Some operation handlers hand the resolved AGI path to helpers owned by
        ``active_genome_index`` rather than reading through ``connect`` directly.
        They still need the same lifecycle gate at the reader boundary.
        """
        if self._verified_file is not None:
            require_same_revision(self.agi_path, self._verified_file)
        if self.need is not ActiveGenomeIndexNeed.NONE:
            ensure_active_genome_index_complete(
                self.agi_path, expected_agi_snapshot_id=self.verified_snapshot_id or self.readiness.get("agi_snapshot_id"),
            )

def open_reader(
    agi_path: str | Path,
    *,
    need: ActiveGenomeIndexNeed,
    genome_build: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_snapshot_id: str | None = None,
    agi_verification_scope: tuple | None = None,
) -> ActiveGenomeIndexReader:
    """Build an :class:`ActiveGenomeIndexReader` bound to one index path.

    The readiness gate is deferred to the moment data is read. When a registry
    digest is supplied, artifact integrity is verified once here and that
    attestation is reused by every reader method. A caller can still inspect
    :attr:`ActiveGenomeIndexReader.readiness` / parse-state and run its own cheap *public*
    prerequisite checks (panel installed? score imported?) before paying — or
    triggering — the gate. ``need`` is carried on the reader and decides what
    the lazy gate raises and what gets stamped ``reference_pending`` downstream.
    """
    path = Path(agi_path)
    before = revision_fingerprint(path) if expected_artifact_sha256 is not None else None
    verified_identity: JsonObject | None = None
    if expected_artifact_sha256 is not None:
        if expected_snapshot_id:
            read_scope.check_snapshot(expected_snapshot_id)
        verified_identity = read_scope.verified_identity(
            path, expected_artifact_sha256, expected_snapshot_id
        ) or verify_immutable_agi_revision(
            path,
            expected_artifact_sha256=expected_artifact_sha256,
            expected_snapshot_id=expected_snapshot_id,
            agi_verification_scope=agi_verification_scope,
        )
    readiness = active_genome_index_readiness(path)
    if verified_identity is not None:
        require_same_revision(path, before)
        read_scope.bind_snapshot(verified_identity.get("agi_snapshot_id"))
        read_scope.remember(path, before, verified_identity, readiness)
    return ActiveGenomeIndexReader(
        agi_path=path,
        need=need,
        readiness=readiness,
        genome_build=genome_build,
        _verified_file=before,
        verified_artifact_sha256=(
            str(verified_identity["agi_artifact_sha256"])
            if verified_identity is not None
            else None
        ),
        verified_snapshot_id=(
            str(verified_identity.get("agi_snapshot_id") or "")
            if verified_identity is not None
            else None
        ),
    )


# Re-export so reader callers have one import for the provisional-answer
# guidance string they stamp on degraded reference reads.
__all__ = ["ActiveGenomeIndexNeed", "ActiveGenomeIndexReader", "open_reader", "REFERENCE_PENDING_NOTE"]
