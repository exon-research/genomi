"""Digest-verified, snapshot-bound portable bundle for personal predictions and finding snapshots.

Packs a genome's completed ``predictions/*.sqlite`` stores and
``finding-snapshots.sqlite`` into a clean, path-free tar archive using SQLite's
online backup API so no WAL sidecars or local paths ever leave the machine.
Every file and the outer bundle carry SHA-256 digests and bind to
``agi_origin_snapshot_id`` so an evidence bundle from one genome can never be
restored onto another.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import tempfile
from typing import Any

from ...runtime.private_storage import PRIVATE_FILE_MODE, ensure_private_directory
from ...runtime.sqlite_support import connect_readonly_sqlite, connect_sqlite
from .container import BackupError, digest, require

JsonObject = dict[str, Any]

BUNDLE_FORMAT = "genomi-personal-evidence/1"
EVIDENCE_BACKUP_SUFFIX = ".evidence.bundle"
EVIDENCE_TRANSFER_SUFFIX = ".evidence.age"
_SAFE_MODEL_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SNAPSHOT_STORE_NAME = "finding-snapshots.sqlite"
_PREDICTIONS_DIR_NAME = "predictions"


@dataclass(frozen=True)
class VerifiedEvidenceBundle:
    """Validated personal evidence artifacts staged for restoration into one AGI work dir."""

    agi_origin_snapshot_id: str
    staging_dir: Path
    prediction_files: dict[str, Path]
    finding_snapshots_file: Path | None


def _sha256_file(path: Path) -> tuple[str, int]:
    checksum = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(block)
            size += len(block)
    return checksum.hexdigest(), size


def _clean_sqlite_copy(source: Path, dest: Path) -> None:
    """Copy a SQLite database into a standalone rollback-journal file via SQLite's backup API."""
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connect_readonly_sqlite(source) as src, connect_sqlite(dest) as dst:
        src.backup(dst)
        dst.execute("pragma journal_mode = delete")
        dst.commit()
    os.chmod(dest, PRIVATE_FILE_MODE)


def _read_prediction_meta(path: Path) -> JsonObject | None:
    try:
        with connect_readonly_sqlite(path) as conn:
            if not conn.execute(
                "select 1 from sqlite_master where type='table' and name='metadata'"
            ).fetchone():
                return None
            rows = conn.execute("select key, value from metadata").fetchall()
    except sqlite3.DatabaseError:
        return None
    out: JsonObject = {}
    for row in rows:
        try:
            out[str(row["key"])] = json.loads(str(row["value"]))
        except json.JSONDecodeError:
            out[str(row["key"])] = row["value"]
    return out


def write_personal_evidence_bundle(
    agi_work_dir: str | Path,
    destination: Path,
    *,
    agi_snapshot_id: str,
    agi_origin_snapshot_id: str | None = None,
) -> JsonObject:
    """Create a digest-verified personal evidence bundle if the genome has any completed artifacts.

    When the genome has neither completed prediction stores nor finding
    snapshots, nothing is written to ``destination`` and empty summary counts
    are returned.
    """
    work_dir = Path(agi_work_dir)
    if not work_dir.is_dir():
        return {"carried_prediction_models": [], "carried_finding_snapshots": False}

    valid_snapshots = {s for s in (agi_snapshot_id, agi_origin_snapshot_id) if s}
    prediction_sources: list[tuple[str, Path, JsonObject]] = []
    pred_dir = work_dir / _PREDICTIONS_DIR_NAME
    if pred_dir.is_dir():
        for sqlite_file in sorted(pred_dir.glob("*.sqlite")):
            model = sqlite_file.stem
            if not _SAFE_MODEL_RE.fullmatch(model):
                continue
            meta = _read_prediction_meta(sqlite_file)
            if not meta or meta.get("materialization_status") != "completed":
                continue
            stored_ids = {meta.get("agi_snapshot_id"), meta.get("agi_origin_snapshot_id")} - {None, ""}
            if not meta.get("agi_snapshot_id") or not valid_snapshots.intersection(stored_ids):
                continue
            prediction_sources.append((model, sqlite_file, meta))

    snapshot_source = work_dir / _SNAPSHOT_STORE_NAME
    has_snapshots = snapshot_source.is_file()

    if not prediction_sources and not has_snapshots:
        return {"carried_prediction_models": [], "carried_finding_snapshots": False}

    with tempfile.TemporaryDirectory(dir=destination.parent) as staging_raw:
        staging = Path(staging_raw)
        entries: list[tuple[str, Path, JsonObject]] = []

        for model, src, meta in prediction_sources:
            staged = staging / _PREDICTIONS_DIR_NAME / f"{model}.sqlite"
            _clean_sqlite_copy(src, staged)
            # The verified export is the immediate parent on the receiving device.
            # Keep the original prediction snapshot and rebind only this staged copy.
            require(_read_prediction_meta(staged) == meta, "prediction_store_changed")
            if meta["agi_snapshot_id"] != agi_snapshot_id:
                with connect_sqlite(staged) as connection:
                    connection.execute(
                        "insert or replace into metadata(key, value) values (?, ?)",
                        ("agi_origin_snapshot_id", json.dumps(agi_snapshot_id)),
                    )
                    connection.commit()
            file_sha, file_size = _sha256_file(staged)
            entries.append(
                (
                    f"{_PREDICTIONS_DIR_NAME}/{model}.sqlite",
                    staged,
                    {
                        "name": f"{_PREDICTIONS_DIR_NAME}/{model}.sqlite",
                        "kind": "personal_prediction_store",
                        "model": model,
                        "library": meta.get("library"),
                        "library_version": meta.get("library_version"),
                        "sha256": file_sha,
                        "size_bytes": file_size,
                    },
                )
            )

        if has_snapshots:
            staged_snap = staging / _SNAPSHOT_STORE_NAME
            _clean_sqlite_copy(snapshot_source, staged_snap)
            snap_sha, snap_size = _sha256_file(staged_snap)
            entries.append(
                (
                    _SNAPSHOT_STORE_NAME,
                    staged_snap,
                    {
                        "name": _SNAPSHOT_STORE_NAME,
                        "kind": "finding_snapshots",
                        "sha256": snap_sha,
                        "size_bytes": snap_size,
                    },
                )
            )

        manifest: JsonObject = {
            "format": BUNDLE_FORMAT,
            "agi_origin_snapshot_id": agi_snapshot_id,
            "files": [info for _arc, _path, info in entries],
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True, indent=2).encode("utf-8")

        pending = staging / "bundle.tar"
        with tarfile.open(pending, "w") as tar:
            m_info = tarfile.TarInfo("manifest.json")
            m_info.size = len(manifest_bytes)
            m_info.mode = 0o600
            m_info.mtime = 0
            tar.addfile(m_info, io.BytesIO(manifest_bytes))
            for arc_name, file_path, _info in entries:
                t_info = tar.gettarinfo(str(file_path), arcname=arc_name)
                t_info.uid = 0
                t_info.gid = 0
                t_info.uname = ""
                t_info.gname = ""
                t_info.mode = 0o600
                t_info.mtime = 0
                with file_path.open("rb") as raw:
                    tar.addfile(t_info, raw)

        os.chmod(pending, PRIVATE_FILE_MODE)
        bundle_sha, bundle_size = _sha256_file(pending)
        os.replace(pending, destination)

    return {
        "sha256": bundle_sha,
        "size_bytes": bundle_size,
        "carried_prediction_models": [model for model, _src, _meta in prediction_sources],
        "carried_finding_snapshots": has_snapshots,
    }


def read_and_verify_evidence_bundle(
    bundle_path: Path,
    expected_sha256: str | None,
    *,
    expected_origin_snapshot_id: str,
    staging: Path,
) -> VerifiedEvidenceBundle:
    """Verify bundle digest, tar hygiene, origin snapshot binding, and per-file digests."""
    require(bundle_path.is_file() and not bundle_path.is_symlink(), "evidence_bundle_missing")
    if expected_sha256 is not None:
        expected = digest(expected_sha256)
        actual, _size = _sha256_file(bundle_path)
        require(actual == expected, "evidence_bundle_digest_mismatch")

    extract_root = staging / "personal_evidence"
    extract_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    extracted: dict[str, Path] = {}

    try:
        with tarfile.open(bundle_path, "r") as tar:
            for member in tar.getmembers():
                require(member.isfile() and not member.issym() and not member.islnk(), "invalid_evidence_bundle")
                name = member.name
                require(
                    name == "manifest.json"
                    or name == _SNAPSHOT_STORE_NAME
                    or (
                        name.startswith(f"{_PREDICTIONS_DIR_NAME}/")
                        and name.endswith(".sqlite")
                        and _SAFE_MODEL_RE.fullmatch(
                            name[len(_PREDICTIONS_DIR_NAME) + 1 : -len(".sqlite")]
                        )
                        is not None
                    ),
                    "invalid_evidence_bundle_member",
                )
                require(name not in extracted, "duplicate_evidence_bundle_member")
                target = extract_root / name
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                src = tar.extractfile(member)
                require(src is not None, "invalid_evidence_bundle")
                with src, target.open("xb") as out:
                    os.fchmod(out.fileno(), PRIVATE_FILE_MODE)
                    shutil.copyfileobj(src, out)
                extracted[name] = target
    except (tarfile.TarError, OSError) as exc:
        raise BackupError("invalid_evidence_bundle") from exc

    require("manifest.json" in extracted, "evidence_bundle_manifest_missing")
    try:
        manifest = json.loads(extracted["manifest.json"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError("invalid_evidence_bundle") from exc

    require(isinstance(manifest, dict) and manifest.get("format") == BUNDLE_FORMAT, "invalid_evidence_bundle")
    require(
        manifest.get("agi_origin_snapshot_id") == expected_origin_snapshot_id,
        "evidence_bundle_snapshot_mismatch",
    )

    declared_files = manifest.get("files")
    require(isinstance(declared_files, list), "invalid_evidence_bundle")
    declared_names: set[str] = set()
    prediction_files: dict[str, Path] = {}
    finding_snapshots_file: Path | None = None

    for entry in declared_files:
        require(isinstance(entry, dict), "invalid_evidence_bundle")
        name = str(entry.get("name") or "")
        require(name in extracted and name != "manifest.json", "invalid_evidence_bundle")
        declared_names.add(name)
        expected_file_sha = digest(entry.get("sha256"))
        actual_file_sha, _size = _sha256_file(extracted[name])
        require(actual_file_sha == expected_file_sha, "evidence_bundle_file_digest_mismatch")
        if name == _SNAPSHOT_STORE_NAME:
            finding_snapshots_file = extracted[name]
        else:
            model = name[len(_PREDICTIONS_DIR_NAME) + 1 : -len(".sqlite")]
            meta = _read_prediction_meta(extracted[name])
            require(
                meta and meta.get("model") == model and meta.get("materialization_status") == "completed"
                and meta.get("agi_snapshot_id")
                and expected_origin_snapshot_id in (meta["agi_snapshot_id"], meta.get("agi_origin_snapshot_id")),
                "evidence_bundle_snapshot_mismatch",
            )
            prediction_files[model] = extracted[name]

    require(declared_names == (set(extracted) - {"manifest.json"}), "invalid_evidence_bundle")
    return VerifiedEvidenceBundle(
        agi_origin_snapshot_id=expected_origin_snapshot_id,
        staging_dir=extract_root,
        prediction_files=prediction_files,
        finding_snapshots_file=finding_snapshots_file,
    )


def restore_verified_evidence_bundle(
    verified: VerifiedEvidenceBundle,
    target_work_dir: str | Path,
) -> JsonObject:
    """Install verified personal predictions and finding snapshots into a restored AGI's work dir."""
    work_dir = ensure_private_directory(Path(target_work_dir))
    restored_models: list[str] = []
    if verified.prediction_files:
        pred_dir = ensure_private_directory(work_dir / _PREDICTIONS_DIR_NAME)
        for model, staged in sorted(verified.prediction_files.items()):
            dest = pred_dir / f"{model}.sqlite"
            tmp = pred_dir / f".{model}.sqlite.tmp"
            shutil.copyfile(staged, tmp)
            os.chmod(tmp, PRIVATE_FILE_MODE)
            os.replace(tmp, dest)
            restored_models.append(model)

    restored_snapshots = False
    if verified.finding_snapshots_file is not None:
        dest_snap = work_dir / _SNAPSHOT_STORE_NAME
        tmp_snap = work_dir / f".{_SNAPSHOT_STORE_NAME}.tmp"
        shutil.copyfile(verified.finding_snapshots_file, tmp_snap)
        os.chmod(tmp_snap, PRIVATE_FILE_MODE)
        os.replace(tmp_snap, dest_snap)
        restored_snapshots = True

    return {
        "restored_prediction_models": restored_models,
        "restored_finding_snapshots": restored_snapshots,
    }
