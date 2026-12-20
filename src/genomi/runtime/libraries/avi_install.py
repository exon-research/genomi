"""Stage, verify and publish an explicitly selected AVI data source."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from ..external import read_manifest, utc_now, write_manifest
from . import avi_format, avi_transfer, registry, transforms
from .spec import LibrarySpec

_MANIFEST = ".genomi-manifest.json"
_SUFFIXES = ("", ".tbi", ".csi", _MANIFEST)


def valid_install(output: Path) -> bool:
    manifest = read_manifest(Path(str(output) + _MANIFEST))
    if not isinstance(manifest, dict) or not manifest.get("version"):
        return False
    try:
        stat = output.stat()
        return (
            output.is_file()
            and manifest.get("format_validated") is True
            and stat.st_size == manifest.get("source_size_bytes")
            and stat.st_mtime_ns == manifest.get("source_mtime_ns")
            and bool(avi_format.index_path(output)) == manifest.get("tabix_indexed")
        )
    except OSError:
        return False


def clean_download(output: Path, *, apply: bool) -> dict[str, Any]:
    """Remove only a managed, named AVI download. Never traverse a download directory."""
    result = {"library": registry.AVI_ID, "status": "absent", "bytes": 0}
    if not output.parent.is_dir():
        return result
    lock = transforms.file_lock(output.parent / ".avi.lock", timeout_seconds=2)
    with lock if apply else contextlib.nullcontext():
        manifest = Path(str(output) + _MANIFEST)
        if not any(os.path.lexists(str(output) + suffix) for suffix in _SUFFIXES):
            return result
        meta = read_manifest(manifest) or {}
        if (not valid_install(output) or meta.get("library") != registry.AVI_ID
                or meta.get("distribution") not in {"official", "huggingface"} or not meta.get("sha256")):
            raise ValueError("Cleanup requires an intact official or Hugging Face AVI download.")
        indexes = [p for ext in (".tbi", ".csi") if os.path.lexists(p := Path(str(output) + ext))]
        files = [output, *indexes, manifest]
        if len(indexes) != 1 or any(p.is_symlink() or not p.is_file() or p.stat().st_nlink != 1 for p in files):
            raise ValueError("Unexpected AVI files or links. Leaving them in place.")
        size = sum(p.stat().st_size for p in files)
        if apply:
            for p in files:
                p.unlink()
        return {**result, "status": "removed" if apply else "preview", "bytes": size,
                "distribution": meta["distribution"], "version": meta["version"]}


def _link(source: Path, target: Path) -> None:
    try:
        target.symlink_to(source)
    except OSError:
        avi_transfer.check_space(target.parent, source.stat().st_size)
        shutil.copyfile(source, target)


def _publish(staged: Path, output: Path) -> None:
    # Move only managed files. The directory may also contain original user downloads.
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        backups = []
        published = []
        try:
            for suffix in _SUFFIXES:
                old = Path(str(output) + suffix)
                new = Path(str(staged) + suffix)
                if old.exists() or old.is_symlink():
                    backup = Path(tmp) / old.name
                    old.replace(backup)
                    backups.append((backup, old))
                if new.exists():
                    new.replace(old)
                    published.append((old, new))
        except BaseException:
            for old, new in reversed(published):
                old.replace(new)
            for backup, old in backups:
                backup.replace(old)
            raise


def _download_mirror(spec: LibrarySpec, staged: Path) -> str:
    remaining = sum(
        max(0, size - (path.stat().st_size if (path := Path(str(staged) + suffix)).exists() else 0))
        for suffix, size, _ in registry.AVI_MIRROR_FILES
    )
    avi_transfer.check_space(staged.parent, remaining)
    for url, (suffix, size, checksum) in zip(spec.source.urls[1:], registry.AVI_MIRROR_FILES, strict=True):
        with avi_transfer.RemoteFile(url) as stream:
            if stream.size != size:
                raise ValueError("Unexpected AVI mirror file size")
            avi_transfer.transfer(stream, Path(str(staged) + suffix), size, checksum=checksum, resume=True)
    return registry.AVI_MIRROR_FILES[0][2]


def refresh_avi(spec: LibrarySpec, output: Path, *, force: bool, **overrides: Any) -> dict[str, Any]:
    local = overrides.get("alphagenome_avi")
    url = overrides.get("alphagenome_avi_url")
    source = overrides.get("alphagenome_avi_source")
    version = overrides.get("alphagenome_avi_version") or os.environ.get("GENOMI_ALPHAGENOME_AVI_VERSION")
    if not any((local, url, source)):
        local = os.environ.get("GENOMI_ALPHAGENOME_AVI_PATH")
        url = os.environ.get("GENOMI_ALPHAGENOME_AVI_URL")
    if sum(map(bool, (local, url, source))) > 1 or source not in (None, "official", "huggingface"):
        raise ValueError("Choose one AVI path, HTTPS URL or named source")
    output.parent.mkdir(parents=True, exist_ok=True)
    with transforms.file_lock(output.parent / ".avi.lock", timeout_seconds=2):
        if not force and valid_install(output):
            previous = read_manifest(Path(str(output) + _MANIFEST))
            if (source and previous.get("distribution") != source) or (version and previous["version"] != version):
                raise ValueError("Different AVI distribution or version installed. Use --force to replace it.")
            return {"status": "cached", "library": spec.id, "output": str(output), "version": previous["version"]}
        if not any((local, url, source)):
            return {
                "status": "manual_source_required",
                "library": spec.id,
                "install_command": f"genomi install --libraries {spec.id} --alphagenome-avi-source official",
            }
        if source == "official":
            url = spec.source.urls[0]
        distribution = source or ("local" if local else "custom_url")
        token = hashlib.sha256(str(url or local or registry.AVI_MIRROR_RELEASE).encode()).hexdigest()[:16]
        work = output.parent / (".avi-stage-" + token)
        work.mkdir(mode=0o700, exist_ok=True)
        staged = work / output.name
        for suffix in _SUFFIXES:
            path = Path(str(staged) + suffix)
            if path.is_symlink() or (suffix and source != "huggingface"):
                path.unlink(missing_ok=True)
        digest = None
        in_place = False
        if source == "huggingface":
            digest = _download_mirror(spec, staged)
            version = version or registry.AVI_MIRROR_RELEASE
        elif url:
            with avi_transfer.RemoteFile(url) as stream:
                if stream.read(4) == b"PK\x03\x04":
                    digest = avi_transfer.extract_zip(stream, staged)
                elif source == "official":
                    raise ValueError("Expected official AlphaGenome AVI ZIP. Check download access.")
                else:
                    stream.seek(0)
                    digest = avi_transfer.transfer(stream, staged, stream.size)
        else:
            original = Path(local).expanduser().resolve(strict=True)
            if zipfile.is_zipfile(original):
                with original.open("rb") as stream:
                    digest = avi_transfer.extract_zip(stream, staged)
            elif original == output.absolute():
                in_place = True
                staged = output
            else:
                for suffix in ("", ".tbi", ".csi"):
                    path = Path(str(original) + suffix)
                    if path.is_file():
                        target = Path(str(staged) + suffix)
                        target.unlink(missing_ok=True)
                        _link(path, target)
        fmt = avi_format.validate(staged)
        idx = avi_format.index_path(staged)
        if source and (not idx or fmt != ("vcf" if source == "huggingface" else "tsv")):
            raise ValueError("Missing index or unexpected AVI format for selected distribution")
        stat = staged.stat()
        meta = {
            "version": version or (f"sha256-{digest[:16]}" if digest else f"local-{stat.st_size}-{stat.st_mtime_ns}"),
            "distribution": distribution,
            "format": fmt,
            "source_size_bytes": stat.st_size,
            "source_mtime_ns": stat.st_mtime_ns,
            "tabix_indexed": bool(idx),
            "format_validated": True,
            **({"sha256": digest} if digest else {}),
        }
        manifest = work / (output.name + _MANIFEST)
        write_manifest(manifest, {"library": spec.id, "downloaded_at_utc": utc_now(), **meta})
        if in_place:
            manifest.replace(Path(str(output) + _MANIFEST))
        else:
            _publish(staged, output)
        work.rmdir()
        return {"status": "completed", "library": spec.id, "output": str(output), **meta}
