"""Active Genome Index canonical source files.

During parse, native BGZF inputs are read through a temporary symlink.
Other inputs are reblocked into a temporary BGZF stream. A private .gzi
lets workers and the deferred reference pass seek by block. Cleanup always
unlinks the private names, leaving the original and its sidecars alone.

The canonical is a **parse-time intermediate**, not a permanent artifact. Once
the build is complete the structured SQLite index is self-sufficient — every
capability tool reads the index alone and never reopens the canonical or the
user's intake. Phase B is the canonical's sole post-Phase-A reader, so it is
reclaimed as soon as the reference tail lands (see `append_reference_pass`); a
single-phase complete build reclaims it immediately.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def _bgzip_threads() -> int:
    # bgzip compression/reindexing parallelizes across threads; leave one core
    # for the decompressor in the pigz|bgzip pipe and the rest of the parse.
    return max(1, min(8, (os.cpu_count() or 1) - 1))

CANONICAL_SOURCE_DIRNAME = "source"
CANONICAL_VCF_FILENAME = "canonical.vcf.gz"
CANONICAL_GZI_FILENAME = "canonical.vcf.gz.gzi"


def canonical_source_dir(agi_work_dir: Path | str) -> Path:
    return Path(agi_work_dir) / CANONICAL_SOURCE_DIRNAME


def canonical_vcf_path(agi_work_dir: Path | str) -> Path:
    return canonical_source_dir(agi_work_dir) / CANONICAL_VCF_FILENAME


def canonical_gzi_path(agi_work_dir: Path | str) -> Path:
    return canonical_source_dir(agi_work_dir) / CANONICAL_GZI_FILENAME


def canonical_paths_for_active_genome_index(agi_path: Path | str) -> tuple[Path, Path]:
    """Return (canonical_path, gzi_path) keyed to a specific Active Genome Index file.

    The canonical lives next to the Active Genome Index it backs, named after
    that Active Genome Index so distinct Active Genome Index files that happen
    to share a parent directory get
    distinct canonical files. Used when `create_active_genome_index` is called directly
    against a plain VCF (the parse_source orchestrator routes through the
    Active Genome Index work dir's `source/` subdirectory instead).
    """

    agi_path = Path(agi_path)
    base = agi_path.stem
    sources = canonical_source_dir(agi_path.parent)
    return sources / f"{base}.canonical.vcf.gz", sources / f"{base}.canonical.vcf.gz.gzi"


def build_canonical_bgzip(
    intake_path: Path | str,
    agi_work_dir: Path | str,
    *,
    force: bool = False,
    canonical_path: Path | str | None = None,
    gzi_path: Path | str | None = None,
) -> dict[str, Any]:
    """Materialize the Active Genome Index-owned canonical bgzip VCF.

    Returns a dict with `canonical_path`, `gzi_path`, `status`
    ("completed" or "cached"). Safe to call repeatedly — re-uses an
    existing canonical when both the bgzip and its `.gzi` index are
    present, unless `force=True`. Optional `canonical_path` /
    `gzi_path` overrides let callers route distinct Active Genome Index files that share
    a parent directory to distinct canonicals.
    """

    intake_path = Path(intake_path).resolve()
    if not intake_path.exists():
        raise FileNotFoundError(intake_path)

    canonical_path = Path(canonical_path) if canonical_path is not None else canonical_vcf_path(agi_work_dir)
    gzi_path = Path(gzi_path) if gzi_path is not None else canonical_gzi_path(agi_work_dir)
    canonical_path.parent.mkdir(parents=True, exist_ok=True)

    for path in (canonical_path, gzi_path):
        if path.parent.is_symlink() or intake_path in {
            path.parent.resolve() / path.name, path.parent.resolve() / (path.name + ".tmp")
        }:
            raise ValueError("canonical_path_conflicts_with_input")
    # A native BGZF can change in place or be replaced. Rebuild its small
    # offset index on each intake, never following a stale link for a new job.
    native = _is_bgzip(intake_path)
    if (not force and not native and not canonical_path.is_symlink()
            and canonical_path.exists() and gzi_path.exists()):
        return {
            "status": "cached",
            "canonical_path": str(canonical_path),
            "gzi_path": str(gzi_path),
        }

    bgzip_exe = shutil.which("bgzip")
    if bgzip_exe is None:
        raise RuntimeError(
            "bgzip CLI not found on PATH; install htslib to build the Active Genome Index canonical bgzip VCF. "
            "On Linux, the tabix package commonly provides bgzip."
        )

    # Stage to a temp path and rename so a crashed parse never leaves a
    # half-written canonical that the schema_version check would mistake
    # for a complete Active Genome Index.
    tmp_canonical = canonical_path.with_suffix(canonical_path.suffix + ".tmp")
    tmp_gzi = gzi_path.with_suffix(gzi_path.suffix + ".tmp")
    for stale in (tmp_canonical, tmp_gzi):
        if stale.is_symlink() or stale.exists():
            stale.unlink()

    threads = _bgzip_threads()

    if native:
        # Keep all writable names in private storage, including the .gzi.
        # A platform without symlink support must fail without copying.
        proc = subprocess.run(
            [bgzip_exe, "-@", str(threads), "--reindex", "--index-name", str(tmp_gzi), str(intake_path)],
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"bgzip --reindex exited with rc={proc.returncode}")
        tmp_canonical.symlink_to(intake_path)
        tmp_canonical.replace(canonical_path)
        tmp_gzi.replace(gzi_path)
        return {
            "status": "completed",
            "canonical_path": str(canonical_path),
            "gzi_path": str(gzi_path),
        }

    bgzip_cmd = [bgzip_exe, "-@", str(threads), "-c", "-i", "-I", str(tmp_gzi)]
    if _looks_like_gzip(intake_path):
        # gzip-compressed intake: decompress → bgzip. Prefer an all-subprocess
        # pipe (pigz > gzip) so no Python sits in the data path; fall back to
        # isal or stdlib gzip if no decompressor binary is found.
        decomp_cmd = shutil.which("pigz") or shutil.which("gzip")
        if decomp_cmd is not None:
            with tmp_canonical.open("wb") as out:
                decomp = subprocess.Popen(
                    [decomp_cmd, "-dc", str(intake_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                proc = subprocess.Popen(bgzip_cmd, stdin=decomp.stdout, stdout=out)
                assert decomp.stdout is not None
                decomp.stdout.close()
                try:
                    rc = proc.wait()
                    if rc != 0:
                        raise RuntimeError(f"bgzip exited with rc={rc}")
                finally:
                    if decomp.poll() is None:
                        decomp.terminate()
                    decomp.wait()
        else:
            try:
                from isal import igzip as _igzip
                source_ctx = _igzip.open(intake_path, "rb")
            except ImportError:
                source_ctx = gzip.open(intake_path, "rb")
            with source_ctx as source, tmp_canonical.open("wb") as out:  # type: ignore[arg-type]
                proc = subprocess.Popen(bgzip_cmd, stdin=subprocess.PIPE, stdout=out)
                try:
                    assert proc.stdin is not None
                    shutil.copyfileobj(source, proc.stdin)  # type: ignore[arg-type]
                    proc.stdin.close()
                finally:
                    rc = proc.wait()
                    if rc != 0:
                        raise RuntimeError(f"bgzip exited with rc={rc}")
    elif _looks_like_bzip2(intake_path) or _looks_like_xz(intake_path):
        # bzip2 / xz intake (e.g. Complete Genomics and some PGP VCF exports):
        # no ubiquitous decompressor binary to pipe, so stream through the
        # stdlib module into bgzip's stdin.
        opener = bz2.open if _looks_like_bzip2(intake_path) else lzma.open
        with opener(intake_path, "rb") as source, tmp_canonical.open("wb") as out:
            proc = subprocess.Popen(bgzip_cmd, stdin=subprocess.PIPE, stdout=out)
            try:
                assert proc.stdin is not None
                shutil.copyfileobj(source, proc.stdin)
                proc.stdin.close()
            finally:
                rc = proc.wait()
                if rc != 0:
                    raise RuntimeError(f"bgzip exited with rc={rc}")
    else:
        # Plain VCF: bgzip < intake > canonical
        with intake_path.open("rb") as source, tmp_canonical.open("wb") as out:
            proc = subprocess.run(bgzip_cmd, stdin=source, stdout=out, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"bgzip exited with rc={proc.returncode}")

    tmp_canonical.replace(canonical_path)
    tmp_gzi.replace(gzi_path)

    return {
        "status": "completed",
        "canonical_path": str(canonical_path),
        "gzi_path": str(gzi_path),
    }


def _looks_like_gzip(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(2) == b"\x1f\x8b"


def _looks_like_bzip2(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(3) == b"BZh"


def _looks_like_xz(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(6) == b"\xfd7zXZ\x00"


def _is_bgzip(path: Path) -> bool:
    """True for a true BGZF (bgzip) file, not just plain gzip.

    A BGZF block begins with the gzip magic + CM=8 + FLG=4 (FEXTRA) and carries
    a "BC" extra subfield (SI1='B', SI2='C') at bytes 12-13. Plain gzip lacks
    the BC subfield and cannot be block-seeked, so it still needs recompression.
    """
    with path.open("rb") as handle:
        head = handle.read(16)
    return len(head) >= 14 and head[0:4] == b"\x1f\x8b\x08\x04" and head[12:14] == b"BC"
