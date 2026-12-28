"""Retain one previous release of a managed genome's private match file."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...active_genome_index.reader import ActiveGenomeIndexReader
from ...runtime.external import file_metadata, read_manifest
from ...runtime.file_digests import fingerprint
from ...runtime.paths import CLINVAR_MATCHES_NAME, WORK_DIR_NAME, genomi_data_root
from ...runtime.private_storage import atomic_write_private_json
from .clinvar_binding import attached_metadata
from .clinvar_files import (
    PREVIOUS_MATCHES, cached_matches, match_checksum, output_lock, require_output_outside_store, require_separate_output,
)
from .connection import _clinvar_snapshot

Record = dict[str, Any]
_MAX_BYTES = 512 * 1024 * 1024
_MANAGED_NAMES = {CLINVAR_MATCHES_NAME, Path(CLINVAR_MATCHES_NAME).with_suffix(".trimmed-query.jsonl").name}


def _digest(manifest: Record, stamp: object) -> str:
    encoded = json.dumps([manifest, stamp], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


@dataclass(frozen=True)
class MatchHistory:
    """The canonical output lock covers both files. Only its manifest can authorize a rotation."""

    output: Path
    identity: Record

    @classmethod
    def for_run(
        cls, output: Path, reader: ActiveGenomeIndexReader, connection: sqlite3.Connection,
    ) -> MatchHistory | None:
        # Never introduce a second file for a caller-chosen export or a mutable index.
        work = output.parent
        if (
            not reader.verified_artifact_sha256 or output.name not in _MANAGED_NAMES
            or work.name != WORK_DIR_NAME or work.is_symlink() or work.parent.is_symlink()
            or work.resolve().parent.parent != genomi_data_root().resolve()
            or not reader.agi_path.resolve().is_relative_to(work.resolve())
        ):
            return None
        # An immutable public index rebuilt from the same VCF can supply a different timestamp in every row.
        imported = (attached_metadata(connection) or {}).get("clinvar_imported_at")
        if not imported:
            return None
        return cls(output, {"agi_artifact_sha256": reader.verified_artifact_sha256, "clinvar_imported_at": imported})

    @property
    def path(self) -> Path:
        return self.output.with_name(f".{self.output.name}.previous")

    @property
    def manifest_path(self) -> Path:
        return Path(f"{self.output}.genomi-manifest.json")

    def _previous(self, current: Record) -> Record | None:
        saved = current.get(PREVIOUS_MATCHES)
        if not isinstance(saved, dict) or not isinstance(saved.get("manifest"), dict):
            return None
        manifest = saved["manifest"]
        if saved.get("sha256") != _digest(manifest, saved.get("file")) or PREVIOUS_MATCHES in manifest:
            return None
        if self.path.is_symlink() or not self.path.is_file() or saved.get("file") != list(fingerprint(self.path)):
            return None
        return manifest

    def _current(self, expected: Record) -> Record | None:
        if self.output.is_symlink() or not self.output.is_file():
            return None
        info = self.output.stat()
        if info.st_size > _MAX_BYTES or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            return None
        # Retain only releases of the same approved revision, evidence store and matching policy.
        keys = {key: value for key, value in expected.items() if key != "clinvar_evidence"}
        keys["agi_artifact_sha256"] = self.identity["agi_artifact_sha256"]
        current = cached_matches(self.output, keys)
        if current and current.get("clinvar_imported_at") and current.get("clinvar_evidence") != expected["clinvar_evidence"]:
            return current
        return None

    def _metadata(self, previous: Record) -> Record:
        previous.pop(PREVIOUS_MATCHES, None)
        stamp = list(fingerprint(self.path))
        return {
            **self.identity,
            PREVIOUS_MATCHES: {"manifest": previous, "file": stamp, "sha256": _digest(previous, stamp)},
        }

    @contextmanager
    def retain(self, expected: Record, *, current: Record | None = None) -> Iterator[Record]:
        """Stage a private hard link. Failed publications leave the old pair in place."""
        metadata = dict(self.identity)
        with ExitStack() as cleanup:
            pending = None
            try:
                current = current or self._current(expected)
                if current and not self.path.is_symlink() and (not self.path.exists() or self._previous(current)):
                    directory = cleanup.enter_context(tempfile.TemporaryDirectory(dir=self.output.parent))
                    pending = Path(directory) / "pending"
                    os.link(self.output, pending, follow_symlinks=False)
                elif not current:
                    # Forcing a refresh need not evict the other release.
                    manifest = read_manifest(self.manifest_path)
                    if isinstance(manifest, dict) and all(manifest.get(k) == v for k, v in self.identity.items()):
                        if self._previous(manifest):
                            metadata[PREVIOUS_MATCHES] = manifest[PREVIOUS_MATCHES]
            except OSError:
                pending = None  # Hard links are optional.
            yield metadata
            if pending is None or not current:
                return
            try:
                if self._previous(current):
                    os.replace(pending, self.path)
                else:
                    # No recognized predecessor. Never overwrite an unrelated file.
                    os.link(pending, self.path, follow_symlinks=False)
                    pending.unlink()
                metadata.update(self._metadata(current))
            except OSError:
                pass  # The new canonical stream can still be used independently.

    def lookup(self, reader: ActiveGenomeIndexReader, expected: Record) -> Record | None:
        with output_lock(self.output):
            if cached := cached_matches(self.output, expected):
                # An older single-generation manifest remains usable at the canonical path.
                if all(cached.get(k, v) == v for k, v in self.identity.items()):
                    return cached
                return None
            if self.path.is_symlink() or not self.path.is_file() or not (current := self._current(expected)):
                return None
            saved = self._previous(current)
            if (
                not saved or any(k not in saved or saved[k] != v for k, v in {**expected, **self.identity}.items())
                or not isinstance(saved.get("stats"), dict)
                or saved.get("output_metadata") != {**file_metadata(self.path), "path": str(self.output)}
                or saved.get("output_sha256") != match_checksum(self.path, expected["sample_input_id"])
            ):
                return None

            release = expected["clinvar_evidence"]
            with _clinvar_snapshot(Path(expected["evidence_db"]), release) as db:
                require_separate_output(self.output, release=release)
                require_output_outside_store(self.output, db)
                reader.ensure_ready()
                if (attached_metadata(db) or {}).get("clinvar_imported_at") != self.identity["clinvar_imported_at"]:
                    raise RuntimeError("ClinVar import changed before matching.")
                # A hard link to the outgoing stream makes the same publication
                # path work for both a freshly computed join and a restored one.
                with self.retain(expected, current=current) as metadata:
                    if self._previous(current) != saved:
                        raise RuntimeError("ClinVar match file changed before publication.")
                    os.replace(self.path, self.output)
                atomic_write_private_json(self.manifest_path, {**saved, **metadata})
                return saved
