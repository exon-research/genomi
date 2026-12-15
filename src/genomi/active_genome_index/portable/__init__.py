"""Portable backups contain an independent revision and its complete archive, if pinned."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .container import BackupError, Contents, read_backup, require, write_backup
from .snapshot import inspect_snapshot, make_snapshot


@dataclass(frozen=True)
class Backup:
    metadata: dict
    contents: Contents
    agi_path: Path
    objects: Path

    def result(self) -> dict:
        return {
            "status": "completed",
            "sha256": self.contents.sha256,
            "size_bytes": self.contents.size_bytes,
            "agi_snapshot_id": self.metadata["agi_snapshot_id"],
            "agi_origin_snapshot_id": self.metadata["agi_origin_snapshot_id"],
            "agi_artifact_sha256": self.contents.agi_artifact_sha256,
            "agi_source_format": self.metadata["agi_source_format"],
            "member_count": len(self.metadata["agi_member_digests"]),
            "includes_archive": bool(self.metadata.get("agi_archive_sha256")),
        }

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
    metadata = inspect_snapshot(agi_path)
    keys = {key for key, _ in _objects(metadata, root=objects)}
    require(keys == contents.objects, "archive_object_mismatch")
    return Backup(metadata, contents, agi_path, objects)


__all__ = ["Backup", "BackupError", "export", "verify"]
