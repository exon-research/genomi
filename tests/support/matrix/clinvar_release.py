"""Temporary ClinVar releases for source-to-capability checks."""
from __future__ import annotations

import gzip
from contextlib import contextmanager
from pathlib import Path

from genomi.runtime.libraries import registry as library_registry


@contextmanager
def installed_clinvar_release(genomi_home: Path, release_text: str, *, file_date: str):
    """Install a ClinVar release as the clinvar-grch37 library for the enclosed calls only."""

    target = genomi_home / library_registry.get("clinvar-grch37").targets[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    header, body = release_text.split("\n", 1)
    with gzip.open(target, "wt", encoding="utf-8") as handle:
        handle.write(f"{header}\n##fileDate={file_date}\n{body}")
    try:
        yield
    finally:
        target.unlink()
