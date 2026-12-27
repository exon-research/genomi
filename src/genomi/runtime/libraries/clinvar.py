"""Build-specific, content-addressed indexes of the registered ClinVar VCFs."""

from __future__ import annotations

import gzip
import os
import re
import tempfile
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import file_digests
from ..paths import genomi_data_root
from . import registry, transforms


@lru_cache(maxsize=8)
def _file_digest(path: Path, identity: tuple[int, ...]) -> str:
    return transforms.sha256_file(path)


def source_digest(source: Path) -> str:
    return file_digests.content_sha256(source, "clinvar", _file_digest, fresh_read=transforms.sha256_file)


def _index_digest(path: Path) -> str:
    """Immutable indexes are published by replacement, never rewritten in place."""
    return file_digests.content_sha256(path, "clinvar", _file_digest)


def index_path(build: str, digest: str) -> Path:
    if build not in ("GRCh37", "GRCh38") or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid ClinVar build or source digest")
    spec = registry.get(f"clinvar-{build.lower()}")
    directory = genomi_data_root() / spec.required_paths[0].parent
    return directory / f"clinvar-{digest}.sqlite"


def _checksum(path: Path) -> Path:
    return path.with_suffix(".sqlite.sha256")


def verified_index(build: str, digest: str) -> dict[str, Any] | None:
    """Validate the published bytes once per file identity, including all INFO blocks."""
    from ...evidence.store.clinvar_index import read_index

    path = index_path(build, digest)
    try:
        if path.is_symlink() or not path.is_file() or _checksum(path).read_bytes() != _index_digest(path).encode():
            return None
    except OSError:
        return None
    return read_index(path, build, digest)


def materialize(source: Path, build: str) -> dict[str, Any]:
    """Publish only a complete, closed SQLite file. Readers never see a partial index."""
    from ...evidence.store.clinvar_index import (
        IncompleteClinVarRelease, build_index, current_allele_index, current_gene_index, read_clinvar_header, read_index,
    )

    digest = source_digest(source)
    target = index_path(build, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    with transforms.file_lock(target.with_suffix(".lock")):
        metadata = verified_index(build, digest)
        if metadata is not None and current_allele_index(metadata) and current_gene_index(metadata):
            # The stored summary keeps only the first value for each header key.
            read_clinvar_header(source, build)
            if source_digest(source) != digest:
                raise IncompleteClinVarRelease("ClinVar changed while awaiting publication")
            return {"status": "cached", "metadata": metadata}
        with tempfile.TemporaryDirectory(prefix=".clinvar-", dir=target.parent) as tmp:
            staged = Path(tmp) / target.name
            try:
                build_index(staged, source, build, digest)
            except (gzip.BadGzipFile, EOFError, UnicodeError, zlib.error) as error:
                raise IncompleteClinVarRelease("Invalid or truncated ClinVar release") from error
            metadata = read_index(staged, build, digest)
            _checksum(staged).write_bytes(_index_digest(staged).encode())
            if metadata is None or source_digest(source) != digest:
                raise IncompleteClinVarRelease("ClinVar source changed or index did not finish")
            os.replace(staged, target)
            os.replace(_checksum(staged), _checksum(target))
        return {"status": "completed", "metadata": metadata}
