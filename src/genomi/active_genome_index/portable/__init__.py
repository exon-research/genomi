"""Portable backups contain an independent revision and its complete archive, if pinned."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .container import BackupError, Contents, read_backup, require, write_backup
from .snapshot import checked_snapshot, inspect_snapshot, make_snapshot


@dataclass(frozen=True)
class _Upgrade:
    source_schema: int
    source_snapshot: str
    artifact_sha256: str
    revised_measurements: int


@dataclass(frozen=True)
class Backup:
    metadata: dict
    contents: Contents
    agi_path: Path
    objects: Path
    upgrade: _Upgrade | None = None

    @property
    def artifact_sha256(self) -> str:
        return self.upgrade.artifact_sha256 if self.upgrade else self.contents.agi_artifact_sha256

    def result(self) -> dict:
        result = {
            "status": "completed",
            "sha256": self.contents.sha256,
            "size_bytes": self.contents.size_bytes,
            "agi_snapshot_id": self.metadata["agi_snapshot_id"],
            "agi_origin_snapshot_id": self.metadata["agi_origin_snapshot_id"],
            "agi_artifact_sha256": self.artifact_sha256,
            "agi_source_format": self.metadata["agi_source_format"],
            "member_count": len(self.metadata["agi_member_digests"]),
            "includes_archive": bool(self.metadata.get("agi_archive_sha256")),
        }
        if self.upgrade:
            result.update(
                upgraded_from_schema_version=self.upgrade.source_schema,
                backup_agi_snapshot_id=self.upgrade.source_snapshot,
                backup_agi_artifact_sha256=self.contents.agi_artifact_sha256,
                revised_measurements=self.upgrade.revised_measurements,
            )
        return result

    def import_archive(self) -> None:
        if manifest := self.metadata.get("agi_archive_sha256"):
            from .. import archive

            archive.import_objects(manifest, self.objects)


def _objects(metadata: dict, *, root: Path | None = None):
    if manifest := metadata.get("agi_archive_sha256"):
        from .. import archive

        audit = archive.audit(manifest, deep=True, root=root)
        require(audit["status"] == "verified"
                and sorted(set(audit["source_digests"])) == metadata["agi_member_digests"],
                "archive_member_mismatch")
        yield from archive.iter_objects(manifest, root=root)


def export(run: dict, destination: Path, staging: Path) -> dict:
    agi_path = staging / "index.sqlite"
    metadata = make_snapshot(run, agi_path)
    contents = write_backup(destination, agi_path, _objects(metadata))
    return Backup(metadata, contents, agi_path, staging / "objects").result()


def verify(path: Path, expected: str | None, staging: Path) -> Backup:
    agi_path = staging / "index.sqlite"
    objects = staging / "objects"
    contents = read_backup(path, expected, agi_path, objects)
    with checked_snapshot(agi_path, allow_upgrade=True) as (db, state):
        metadata = state["metadata"]
        keys = {key for key, _ in _objects(metadata, root=objects)}
        require(keys == contents.objects, "archive_object_mismatch")
        if state["complete"]:
            return Backup(metadata, contents, agi_path, objects)

        from ..migration import upgrade_portable_snapshot
        from ..revisions import compute_agi_artifact_sha256

        current = staging / "upgraded.sqlite"
        revised = upgrade_portable_snapshot(db, agi_path, state, current)
    # Preserve the package digest. Registration pins the verified, converted bytes.
    upgraded = inspect_snapshot(current)
    details = _Upgrade(metadata["schema_version"], metadata["agi_snapshot_id"],
                       compute_agi_artifact_sha256(current), revised)
    return Backup(upgraded, contents, current, objects, details)


__all__ = ["Backup", "BackupError", "export", "verify"]
