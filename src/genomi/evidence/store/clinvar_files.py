"""Publication and verification of private ClinVar match artifacts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sqlite3
from typing import TYPE_CHECKING, Any, TextIO

from ...runtime.external import file_metadata, matching_manifest, read_manifest, utc_now
from ...runtime.file_digests import content_sha256, fingerprint
from ...runtime.libraries import manager
from ...runtime.libraries.transforms import file_lock, sha256_file
from ...runtime.private_storage import atomic_private_text_writer, atomic_write_private_json, refuse_symlink
from . import clinvar_binding
from .constants import CLINVAR_MATCH_RULE_SET_VERSION, SHARED_EVIDENCE_ALIAS
from .sample_scope import SampleEvidenceScope

if TYPE_CHECKING:
    from .clinvar_history import MatchHistory

Record = dict[str, Any]
PREVIOUS_MATCHES = "previous_matches"


def output_lock(output: Path) -> file_lock:
    return file_lock(Path(f"{output}.genomi-clinvar.lock"), temporary=True)


def output_paths(output: Path) -> tuple[Path, Path, Path]:
    """Include both sidecars when checking destinations before acquiring a lock."""
    return output, Path(f"{output}.genomi-manifest.json"), output_lock(output).path


def require_separate_output(output: Path, *inputs: Path | None, release: Record | None = None) -> None:
    """Protect both the input and its manifest from an overlapping destination."""
    protected = {item.resolve() for item in inputs if item is not None}
    # A pinned or manually imported release can outlive its original VCF.
    # Keep its recorded path reserved without reopening the source.
    source = (release or {}).get("source")
    if isinstance(source, dict) and source.get("path"):
        protected.add(Path(source["path"]).resolve())
    for target in output_paths(output):
        refuse_symlink(target)
        if target.resolve() in protected:
            raise ValueError("ClinVar output must be separate from the evidence inputs.")


def require_output_outside_store(output: Path, connection: sqlite3.Connection) -> None:
    """Protect attached stores and any pinned index not needed by a population-only read."""
    databases = {name: Path(path) for _, name, path in connection.execute("pragma database_list") if path}
    protected = set(databases.values())
    for schema in ("main", SHARED_EVIDENCE_ALIAS):
        if schema in databases and (binding := clinvar_binding.binding_for(connection, schema)):
            protected.add(manager.clinvar_index_path(binding["build"], binding["sha256"]))
    paths = [Path(f"{path}{suffix}") for path in protected for suffix in ("", "-wal", "-shm", "-journal")]
    require_separate_output(output, *paths)


def match_checksum(path: Path, sample_input_id: str | None) -> str:
    return content_sha256(path, ("clinvar-matches", sample_input_id), lambda current, _: sha256_file(current))


def _matches_output(path: Path, manifest: Record) -> bool:
    return (
        manifest.get("output_metadata") == file_metadata(path)
        and manifest.get("output_sha256") == match_checksum(path, manifest["sample_input_id"])
    )


def match_manifest(matches: Path) -> Record:
    manifest = read_manifest(f"{matches}.genomi-manifest.json")
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("sample_input_id") and not _matches_output(matches, manifest):
        raise ValueError("ClinVar match provenance does not match the supplied records.")
    # Inventory provenance belongs to this generation alone.
    manifest.pop(PREVIOUS_MATCHES, None)
    return manifest


def match_release(
    matches: Path, scope: SampleEvidenceScope, build: str, *, installed: str | None, digest: str | None,
) -> tuple[bool, str | None, str | None]:
    """Check the locked file against the approved snapshot and its annotation release."""
    from .clinvar_release import installed_release

    try:
        manifest = match_manifest(matches)
    except (OSError, ValueError):
        return False, None, None
    if (
        scope.public_only
        or manifest.get("rule_set_version") != CLINVAR_MATCH_RULE_SET_VERSION
        or manifest.get("sample_input_id") != scope.agi_snapshot_id
        or manifest.get("input_active_genome_index") != file_metadata(scope.agi_path)
        or manifest.get("genome_build") != build
        or not isinstance(manifest.get("clinvar_evidence"), dict)
    ):
        return False, None, None
    evidence = manifest["clinvar_evidence"]
    cache_build = manifest.get("cache_genome_build")
    version = evidence.get("source_version")
    if (
        cache_build not in ("GRCh37", "GRCh38")
        or evidence.get("genome_build") != cache_build
        or (version is not None and not isinstance(version, str))
    ):
        return False, None, None
    # Lifted matches use the release on the library assembly.
    if cache_build != build:
        from ...clinvar_match_model import ClinVarLifters
        from ...runtime.liftover import LiftoverConfigurationError

        try:
            if manifest.get("chain_sha256") != ClinVarLifters.for_builds(build, cache_build).digests:
                return False, None, None
        except (OSError, LiftoverConfigurationError):
            return False, None, None
        installed = installed_release(cache_build)
        digest = manager.installed_clinvar_digest(cache_build)
    current = (not installed or version == installed) and (not digest or evidence.get("source_sha256") == digest)
    identity = manifest.get("output_sha256") if current else None
    return current, version if cache_build == build else None, identity


def cached_matches(output: Path, expected: Record) -> Record | None:
    cached = matching_manifest(f"{output}.genomi-manifest.json", expected, required_paths=[output])
    if cached and isinstance(cached.get("stats"), dict) and _matches_output(output, cached):
        return cached
    return None


@contextmanager
def match_writer(
    output: Path, sample: Path, expected: Record, *, history: MatchHistory | None = None,
) -> Iterator[tuple[TextIO, Record]]:
    """Serialize writers so a manifest always commits the bytes from its own sample."""
    stats: Record = {}
    require_separate_output(output, release=expected.get("clinvar_evidence"))
    before = fingerprint(sample.resolve(strict=True))
    with output_lock(output):
        # Commit the retained generation only after publishing the new stream.
        with ExitStack() as publication:
            with atomic_private_text_writer(output) as handle:
                yield handle, stats
                if fingerprint(sample.resolve(strict=True)) != before:
                    raise RuntimeError("Sample changed during ClinVar matching.")
                retained = publication.enter_context(history.retain(expected)) if history else {}
        atomic_write_private_json(f"{output}.genomi-manifest.json", {
            **expected,
            **retained,
            "created_at_utc": utc_now(),
            "output_metadata": file_metadata(output),
            "output_sha256": match_checksum(output, expected["sample_input_id"]),
            "stats": stats,
        })
