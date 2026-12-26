"""Bind evidence reads and ClinVar matches to the same approved revision."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext

from ...active_genome_index.active_genome_index import ActiveGenomeIndexNeed
from ...active_genome_index.read_scope import SnapshotChanged
from ...evidence.store.clinvar_files import output_lock
from ...evidence.store.sample_scope import SampleEvidenceScope
from .agi_access import _approval_error, approved_agi_record, open_agi, resolve_agi_record
from .clinvar_library_gap import stale_context
from .coerce import _approved_research_db, _optional_path, _standalone_research_db, _with_context
from .errors import JsonObject, OperationError


@contextmanager
def gather_context(
    params: JsonObject, *, operation: str, need: ActiveGenomeIndexNeed, require_agi: bool = False,
) -> Iterator[tuple[JsonObject, SampleEvidenceScope, JsonObject | None]]:
    """Keep explicit public stores usable independently of a personal index."""
    require_matches = require_agi or bool(params.get("matches"))
    include = params.get("include_active_genome_index")
    require_reader = require_matches or bool(params.get("agi_id")) or include is True
    if include is False and require_reader:
        raise OperationError("invalid_params", "Remove agi_id and matches to gather public evidence only.")
    agi_reader = None
    if require_reader or (include is not False and not _standalone_research_db(params)):
        agi_reader = open_agi(
            need=need, params=params, optional=not require_reader,
            action="reading cached sample evidence",
        )
    resolved = _with_context(params, db=True, matches=agi_reader is not None, genome_build=True)
    scope = SampleEvidenceScope()
    if agi_reader is not None:
        agi_reader.ensure_ready()
        scope = SampleEvidenceScope(
            agi_reader.agi_path, agi_reader.verified_snapshot_id,
            approved_store=_approved_research_db(resolved),
            agi_id=approved_agi_record(params, agi_reader)["agi_id"],
        )
    matches = _optional_path(resolved, "matches")
    # Hold the publisher's lock from manifest validation through consumption.
    # Optional matches are absent until a scan has been run. A caller-supplied
    # path or a risk investigation still needs to report the missing artifact.
    lock = output_lock(matches) if matches and matches.parent.is_dir() else nullcontext()
    with lock:
        if matches and not require_matches and not matches.is_file():
            resolved.pop("matches", None)
        gap = stale_context(resolved, operation=operation, sample_scope=scope)
        yield resolved, scope, gap
        if agi_reader is not None:
            agi_reader.ensure_ready()
            current = resolve_agi_record(params, require_approved=True)
            if current is None:
                raise _approval_error("reading cached sample evidence")
            if current.get("agi_snapshot_id") != scope.agi_snapshot_id:
                raise SnapshotChanged("The selected genome changed while reading cached evidence.")
