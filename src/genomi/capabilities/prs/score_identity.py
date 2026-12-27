"""Tie the ordered score terms and their interpretation to one imported file."""

from __future__ import annotations

import gzip
import hashlib
import json
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import score_source

JsonObject = dict[str, Any]
# Runtime locations, timestamps and enrichment from the catalog are independent
# of the file. These fields determine how its imported terms are interpreted.
_INPUTS = (
    "pgs_id", "genome_build", "scoring_file_sha256", "coordinate_basis",
    "scoring_file_metadata", "weight_model", "variant_count", "skipped",
)


def rows_digest(variants: Iterable[JsonObject]) -> str:
    encode = json.JSONEncoder(sort_keys=True, separators=(",", ":"), allow_nan=False).encode
    digest = hashlib.sha256()
    for variant in variants:
        digest.update(encode(variant).encode() + b"\n")
    return digest.hexdigest()


def database_revision(path: Path) -> tuple[int, ...]:
    # Published scoring databases are closed, single-file snapshots. An active
    # journal can hold data which would not be covered by the file digest.
    if any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Score database has an active journal.")
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def inputs_digest(manifest: JsonObject, database: Path) -> str:
    """Verify the local artifact without encoding millions of terms as JSON."""
    fields = {key: manifest[key] for key in _INPUTS}
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False)
    with database.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256")
    digest.update(b"\0" + text.encode())
    return digest.hexdigest()


def retained_file_matches(directory: Path, manifest: JsonObject) -> bool:
    """Check only the local retained copy, even if the score directory moved."""
    name = Path(str(manifest.get("source_file") or "")).name
    path = directory / name
    if not name or path.is_symlink() or not path.is_file():
        return False
    opener = gzip.open if path.name.endswith(".gz") else open
    try:
        before = path.stat()
        with opener(path, "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != manifest["scoring_file_sha256"] or not score_source.valid_interpretation(path, manifest):
            return False
        after = path.stat()
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if path.is_symlink() or any(getattr(before, key) != getattr(after, key) for key in fields):
            return False
    except (OSError, ValueError, EOFError, zlib.error):
        return False
    return True
