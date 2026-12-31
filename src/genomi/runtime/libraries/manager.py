"""The single code path for every Genomi data source.

The `genomi install` command and runtime library checks use the central
registry. A capability calls :func:`ensure` to check availability and
obtain an install request for a missing library. The installer calls
:func:`refresh` to download the selected resources.

The dict shapes returned by :func:`status` and :func:`missing_request` are
load-bearing: ``evidence/envelope.py`` reads ``missing_library`` /
``install_command`` (→ blocked_missing_library) and ``status=="source_unavailable"``
(→ cannot_answer_yet).
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
import json
import os
import platform
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import source_fetch
from ..external import file_metadata, matching_manifest, read_manifest, utc_now, write_manifest
from ..paths import genomi_data_root, prs_score_dir
from ..source_fetch import manifest_path as _manifest_path
from . import clinvar, reference_files, reference_genotypes, registry
from .spec import Freshness, Kind, LibrarySpec, Transform
from . import transforms

# Re-exported registry helpers so consumers depend only on the manager.
from .registry import all_ids, all_specs, get, has, purposes, resolve_selection  # noqa: F401

_ONLINE_PROBE_TIMEOUT = 10
_LINUX_X64_MACHINES = {"x86_64", "amd64"}


# --------------------------------------------------------------------------- #
# Path + identity helpers
# --------------------------------------------------------------------------- #
def _resolve(rel: Path, root: str | Path | None) -> Path:
    return genomi_data_root(root) / rel


def _required_paths(spec: LibrarySpec, root: str | Path | None) -> list[Path]:
    return [_resolve(rel, root) for rel in spec.required_paths]


@contextlib.contextmanager
def avi_match_source():
    """Keep download replacement and cleanup out of an active match."""
    output = _required_paths(registry.get(registry.AVI_ID), None)[0]
    if not output.parent.is_dir():
        yield None
        return
    with transforms.file_lock(output.parent / ".avi.lock", timeout_seconds=2):
        yield output if status(registry.AVI_ID)["installed"] else None


def finish_avi_match(*, remove: bool, fingerprint: str) -> dict[str, Any]:
    """Inspect or release the matched download while avi_match_source holds its lock."""
    from .avi_install import finish_download

    output = _required_paths(registry.get(registry.AVI_ID), None)[0]
    try:
        if not output.resolve().is_relative_to(genomi_data_root().resolve()):
            return {"status": "unmanaged"}
        return finish_download(output, remove=remove, fingerprint=fingerprint)
    except OSError:
        return {"status": "cleanup_failed" if remove else "unavailable"}


def clinvar_index_path(genome_build: str, digest: str) -> Path:
    return clinvar.index_path(genome_build, digest)


def verified_clinvar_index(genome_build: str, digest: str) -> dict[str, Any] | None:
    return clinvar.verified_index(genome_build, digest)


def installed_clinvar_digest(genome_build: str) -> str | None:
    if genome_build not in {"GRCh37", "GRCh38"}:
        return None
    library = status(f"clinvar-{genome_build.lower()}")
    if not library["installed"]:
        return None
    return clinvar.source_digest(Path(library["required_paths"][0]))


def current_clinvar_index(genome_build: str) -> dict[str, Any] | None:
    """Inspect an existing index without building one or installing a library."""
    digest = installed_clinvar_digest(genome_build)
    return verified_clinvar_index(genome_build, digest) if digest else None


def materialize_clinvar_index(genome_build: str) -> dict[str, Any]:
    """Index the installed public library. No run database or sample enters the builder."""
    library = status(f"clinvar-{genome_build.lower()}")
    if not library["installed"]:
        raise FileNotFoundError(f"ClinVar library for {genome_build} is not installed")
    return clinvar.materialize(Path(library["required_paths"][0]), genome_build)


def _user_agent(spec: LibrarySpec) -> str:
    return spec.source.user_agent or registry.USER_AGENT


def _install_libraries(spec: LibrarySpec) -> list[str]:
    """Library ids `genomi install` must run to materialize this spec — a derived
    panel needs its inputs installed first, everything else is just itself."""
    if spec.kind is Kind.DERIVED:
        return [*spec.source.derived_from, spec.id]
    return [spec.id]


def _platform_skip_reason(spec: LibrarySpec) -> str | None:
    if not spec.platform_linux_x64_only:
        return None
    machine = platform.machine().lower()
    if sys.platform == "linux" and machine in _LINUX_X64_MACHINES:
        return None
    return f"linux x86_64 only; current platform is sys.platform={sys.platform!r}, machine={machine or 'unknown'!r}"


def _source_status(url: str, exc: BaseException) -> dict[str, Any]:
    status: dict[str, Any] = {
        "reachable": False,
        "url": url,
        "error": str(exc),
    }
    if isinstance(exc, urllib.error.HTTPError):
        status["http_status"] = exc.code
    return status


def install_command(library_ids: list[str] | tuple[str, ...]) -> str:
    return f"genomi install --libraries {','.join(library_ids)}"


def api_base(library_id: str) -> str:
    spec = registry.get(library_id)
    if not spec.source.api_base:
        raise ValueError(f"{library_id} does not declare an API base")
    return spec.source.api_base


def source_url(library_id: str, index: int = 0) -> str:
    spec = registry.get(library_id)
    try:
        return spec.source.urls[index]
    except IndexError as exc:
        raise ValueError(f"{library_id} does not declare source URL {index}") from exc


def _install_command_for_spec(spec: LibrarySpec) -> str:
    command = install_command(_install_libraries(spec))
    if spec.id == "msigdb-hallmark":
        # A placeholder for the user's own download, written so no part of it reads as a host path.
        return f"{command} --msigdb-gmt <h.all.symbols.gmt>"
    if spec.id == "alphagenome-avi-grch38":
        return f"{command} --alphagenome-avi-source official"
    return command


def parameterized_library_id(template_id: str, key: str) -> str:
    if template_id == "prs-scoring-file":
        return str(key).strip().upper() or "local_prs_score_cache"
    spec = registry.get(template_id)
    if spec.kind is not Kind.PARAMETERIZED:
        raise ValueError(f"{template_id} is not a parameterized library")
    return str(key).strip() or template_id


def prs_scoring_file_dir(score_id: str, genome_build: str = "GRCh38", *, root: str | Path | None = None) -> Path:
    registry.get("prs-scoring-file")
    return prs_score_dir(score_id, genome_build, root=root)


def prs_scoring_file_root(genome_build: str = "GRCh38", *, root: str | Path | None = None) -> Path:
    return prs_scoring_file_dir("placeholder", genome_build, root=root).parents[1]


def prs_scoring_file_staging_dir(genome_build: str, *, root: str | Path | None = None) -> Path:
    parent = prs_scoring_file_root(genome_build, root=root)
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=".import-", dir=parent))


def publish_prs_scoring_file_cache(
    staging_dir: str | Path,
    target_dir: str | Path,
    *,
    force: bool,
    existing_cache_valid: Callable[[Path], bool] | None = None,
) -> str:
    staging = Path(staging_dir)
    target = Path(target_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if existing_cache_valid is not None and existing_cache_valid(target) and not force:
            return "already_exists"
        _replace_library_directory(staging, target)
        return "published"
    staging.replace(target)
    return "published"


def _replace_library_directory(staging_dir: Path, target_dir: Path) -> None:
    backup_dir = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.old-", dir=target_dir.parent))
    backup_dir.rmdir()
    target_dir.replace(backup_dir)
    try:
        staging_dir.replace(target_dir)
    except Exception:
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        backup_dir.replace(target_dir)
        raise
    else:
        shutil.rmtree(backup_dir, ignore_errors=True)


def prs_scoring_file_status(
    *,
    score_id: str | None,
    genome_build: str,
    score_dir: str | Path | None = None,
    installed: bool | None = None,
    validation: dict[str, Any] | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    spec = registry.get("prs-scoring-file")
    clean_score = str(score_id or "").strip().upper()
    directory = Path(score_dir).expanduser() if score_dir else prs_scoring_file_dir(clean_score or "unknown", genome_build, root=root)
    manifest_path = directory / "manifest.json"
    variants_db = directory / "variants.sqlite"
    required_paths = [manifest_path, variants_db]
    existing_paths = [path for path in required_paths if path.exists()]
    installed_value = bool(installed) if installed is not None else len(existing_paths) == len(required_paths)
    library_id = parameterized_library_id(spec.id, clean_score) if clean_score else "local_prs_score_cache"
    command = _prs_scoring_file_import_command(clean_score, genome_build) if clean_score else ""
    return {
        "library": library_id,
        "template_library": spec.id,
        "title": f"PGS Catalog score {clean_score}" if clean_score else spec.title,
        "kind": spec.kind.value,
        "installed": installed_value,
        "status": "installed" if installed_value else "not_installed",
        "genome_build": genome_build,
        "score_dir": str(directory),
        "manifest_path": str(manifest_path),
        "variants_db": str(variants_db),
        "required_paths": [str(path) for path in required_paths],
        "existing_paths": [str(path) for path in existing_paths],
        "missing_paths": [str(path) for path in required_paths if not path.exists()],
        "validation": validation or {},
        "install_libraries": [spec.id],
        "install_command": command,
        "helps": spec.helps,
    }


def prs_scoring_file_missing_request(
    *,
    score_id: str | None,
    genome_build: str,
    score_dir: str | Path | None = None,
    validation: dict[str, Any] | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    status_payload = prs_scoring_file_status(
        score_id=score_id,
        genome_build=genome_build,
        score_dir=score_dir,
        installed=False,
        validation=validation,
        root=root,
    )
    return {
        "missing_library": status_payload,
        "ask_user": _prs_scoring_file_ask_user(status_payload),
    }


def download_prs_scoring_file(url: str, target: str | Path, *, user_agent: str | None = None) -> None:
    spec = registry.get("prs-scoring-file")
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": user_agent or _user_agent(spec)})
    with urllib.request.urlopen(request, timeout=120) as response:
        target_path.write_bytes(response.read())


def _prs_scoring_file_import_command(score_id: str, genome_build: str) -> str:
    params = {"pgs_id": score_id or "<PGS_ID>", "genome_build": genome_build}
    return f"genomi call prs.import_scoring_file --params '{json.dumps(params, separators=(',', ':'))}'"


def _prs_scoring_file_ask_user(status_payload: dict[str, Any]) -> dict[str, str]:
    return {
        "question": f"{status_payload['title']} is not in the local score cache. Import it from PGS Catalog now?",
        "install_command": str(status_payload.get("install_command") or ""),
        "decline_effect": "Skip PRS calculation for this score; do not treat the missing local score file as negative risk evidence.",
    }


# --------------------------------------------------------------------------- #
# per-score reference genotypes (parameterized cache over the online panel)
# --------------------------------------------------------------------------- #
PRS_REFERENCE_VARIANT_LIMIT = reference_genotypes.VARIANT_LIMIT


def prs_reference_genotypes_status(
    *,
    score_id: str,
    genome_build: str,
    variants_digest: str | None = None,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> dict[str, Any]:
    return reference_genotypes.status(
        score_id=score_id, genome_build=genome_build, variants_digest=variants_digest,
        requires_score_dir=requires_score_dir, root=root,
    )


def prs_reference_genotypes_missing_request(
    *,
    score_id: str,
    genome_build: str,
    variants_digest: str | None = None,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> dict[str, Any]:
    return reference_genotypes.missing_request(
        score_id=score_id, genome_build=genome_build, variants_digest=variants_digest,
        requires_score_dir=requires_score_dir, root=root,
    )


def materialize_prs_reference_genotypes(
    *,
    score_id: str,
    genome_build: str,
    requests: list[reference_genotypes.VariantRequest],
    variants_digest: str,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Fetch the panel genotypes one score still lacks. Resumes a partial cache."""
    return reference_genotypes.materialize(
        score_id=score_id,
        genome_build=genome_build,
        requests=requests,
        variants_digest=variants_digest,
        requires_score_dir=requires_score_dir,
        root=root,
    )


def load_prs_reference_genotypes(
    *,
    score_id: str,
    genome_build: str,
    variant_indexes: list[int],
    requires_score_dir: bool = False,
    variants_digest: str | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    return reference_genotypes.load_dosages(
        score_id=score_id, genome_build=genome_build, variant_indexes=variant_indexes,
        variants_digest=variants_digest, requires_score_dir=requires_score_dir, root=root,
    )


# --------------------------------------------------------------------------- #
# status / inventory
# --------------------------------------------------------------------------- #
def _valid_install(spec: LibrarySpec, required: list[Path], root: str | Path | None) -> bool:
    if _is_binary_release(spec):
        return _all_executable(required)
    if spec.id == registry.AVI_ID:
        from .avi_install import valid_install

        return valid_install(required[0])
    from ...capabilities.ancestry import policy

    for panel in policy.PANELS:
        if spec.id == panel.library:
            from ...capabilities.ancestry.reference_panels import panel_installed

            return panel_installed(panel.genome_build, root)
    return True


def status(library_id: str, *, root: str | Path | None = None) -> dict[str, Any]:
    """Installed/missing state for a library, in the shape envelope + callers read."""
    spec = registry.get(library_id)
    base = {
        "library": spec.id,
        "title": spec.title,
        "kind": spec.kind.value,
        "size_class": spec.size_class,
        "manual_source_required": spec.manual_source_required,
        "install_libraries": _install_libraries(spec),
        "install_command": _install_command_for_spec(spec),
        "helps": spec.helps,
    }
    if spec.kind is Kind.PARAMETERIZED:
        return {
            **base,
            "installed": False,
            "status": "parameterized_template",
            "required_paths": [],
            "existing_paths": [],
            "missing_paths": [],
            "install_libraries": [],
            "install_command": "",
        }
    if spec.is_online:
        return {
            **base,
            "installed": True,
            "status": "online",
            "required_paths": [],
            "existing_paths": [],
            "missing_paths": [],
        }
    required = _required_paths(spec, root)
    if spec.transform is Transform.GUNZIP_FAIDX:
        pair = reference_files.installed_pair(required[0])
        if pair is not None:
            required = list(pair)
        elif all(path.exists() for path in required):
            paths = [str(path) for path in required]
            return {**base, "installed": False, "status": "invalid_install",
                    "required_paths": paths, "existing_paths": paths, "missing_paths": []}
    existing = [path for path in required if path.exists()]
    missing = [path for path in required if not path.exists()]
    platform_reason = _platform_skip_reason(spec)
    if platform_reason:
        return {
            **base,
            "installed": False,
            "status": "not_applicable",
            "reason": platform_reason,
            "required_paths": [str(path) for path in required],
            "existing_paths": [str(path) for path in existing],
            "missing_paths": [str(path) for path in missing],
        }
    if not missing and not _valid_install(spec, required, root):
        paths = [str(path) for path in required]
        return {**base, "installed": False, "status": "invalid_install",
                "required_paths": paths, "existing_paths": paths, "missing_paths": []}
    if not missing:
        state = "installed"
    elif spec.manual_source_required:
        state = "manual_source_required"
    else:
        state = "not_installed"
    return {
        **base,
        "installed": not missing,
        "status": state,
        "required_paths": [str(path) for path in required],
        "existing_paths": [str(path) for path in existing],
        "missing_paths": [str(path) for path in missing],
    }


def installed_version(library_id: str, *, root: str | Path | None = None) -> dict[str, Any]:
    """What the installed copy of an offline library records about its version.

    ``release`` is the source's own release label, read from the installed file
    for libraries that declare ``release_header``. ``retrieved_at_utc`` and
    ``source_last_modified`` come from the manifest :func:`refresh` wrote. A
    fact the installed copy does not record is left out.
    """
    spec = registry.get(library_id)
    version: dict[str, Any] = {"library": spec.id}
    if not spec.targets:
        return version
    target = _resolve(spec.targets[0], root)
    if not target.is_file():
        return version
    if spec.release_header:
        release = transforms.read_header_value(target, spec.release_header)
        if release:
            version["release"] = release
    manifest = read_manifest(_manifest_path(target)) or {}
    if spec.id == registry.AVI_ID and manifest.get("version"):
        version["release"] = manifest["version"]
    if manifest.get("downloaded_at_utc"):
        version["retrieved_at_utc"] = manifest["downloaded_at_utc"]
    if manifest.get("last_modified"):
        version["source_last_modified"] = manifest["last_modified"]
    return version


def _inventory_ids() -> list[str]:
    """Every registry id except the parameterized per-key template."""
    return [spec.id for spec in registry.all_specs() if spec.kind is not Kind.PARAMETERIZED]


def inventory(*, root: str | Path | None = None) -> dict[str, Any]:
    statuses = [status(library_id, root=root) for library_id in _inventory_ids()]
    installed_count = sum(1 for item in statuses if item["installed"])
    not_applicable_count = sum(1 for item in statuses if item["status"] == "not_applicable")
    manual_source_required_count = sum(1 for item in statuses if item["status"] == "manual_source_required")
    missing_count = sum(1 for item in statuses if item["status"] == "not_installed")
    return {
        "genomi_home": str(genomi_data_root(root)),
        "libraries": statuses,
        "summary": {
            "library_count": len(statuses),
            "installed_count": installed_count,
            "missing_count": missing_count,
            "manual_source_required_count": manual_source_required_count,
            "not_applicable_count": not_applicable_count,
        },
    }


# --------------------------------------------------------------------------- #
# ensure (runtime, never downloads) + missing_request
# --------------------------------------------------------------------------- #
def _intent_help(library: str, intent: str, default_help: str) -> str:
    clean_intent = intent.strip()
    if not clean_intent:
        return default_help
    return f"For this intent ({clean_intent}), {library} {default_help}."


def missing_request(
    library_id: str,
    *,
    intent: str,
    operation: str,
    genome_build: str | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """The "please install" envelope a tool returns when an offline library is
    missing. Shape is load-bearing for ``evidence/envelope.py``."""
    st = status(library_id, root=root)
    return {
        "status": "requires_library_install",
        "tool_will_work": False,
        "operation": operation,
        "intent": intent,
        "genome_build": genome_build,
        # What is missing and how to get it; where it would sit on this machine is not the host's concern.
        "missing_library": {key: value for key, value in st.items() if not key.endswith("_paths")},
        "how_it_helps": _intent_help(st["library"], intent, st["helps"]),
        "ask_user": {
            "question": (
                f"{st['title']} is not installed. Install {', '.join(st['install_libraries'])} "
                f"so Genomi can use it for this request?"
            ),
            "install_command": st["install_command"],
            "decline_effect": "The tool should skip this evidence library and avoid interpreting missing library data as negative evidence.",
        },
    }


def ensure(
    library_id: str,
    *,
    intent: str = "",
    operation: str = "",
    genome_build: str | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Report whether a source is ready to use — never downloads.

    - Offline present → ``available`` (no network round-trip on the hot path).
    - Offline missing → :func:`missing_request` verbatim (always ask the user).
    - Online → a reachability probe → ``available`` or ``source_unavailable``.
    """
    spec = registry.get(library_id)
    if spec.kind is Kind.PARAMETERIZED:
        return status(library_id, root=root)
    if spec.is_online:
        return _probe_online(spec)
    st = status(library_id, root=root)
    if st["installed"]:
        return {**st, "status": "available"}
    if st["status"] == "not_applicable":
        return {
            **st,
            "tool_will_work": False,
            "operation": operation,
            "intent": intent,
            "genome_build": genome_build,
        }
    return missing_request(
        library_id, intent=intent, operation=operation, genome_build=genome_build, root=root
    )


def _probe_online(spec: LibrarySpec) -> dict[str, Any]:
    api_base = spec.source.api_base or ""
    request = urllib.request.Request(api_base, method="HEAD")
    request.add_header("User-Agent", _user_agent(spec))
    try:
        urllib.request.urlopen(request, timeout=_ONLINE_PROBE_TIMEOUT).close()
        reachable, error = True, None
    except urllib.error.HTTPError:
        # An HTTP status means the host answered — the API endpoint is reachable;
        # a 4xx/5xx on a bare HEAD of the base URL is not an availability signal.
        reachable, error = True, None
    except (urllib.error.URLError, OSError) as exc:
        reachable, error = False, str(exc)
    if reachable:
        return {"status": "available", "library": spec.id, "kind": "online", "api_base": api_base}
    return {
        "status": "source_unavailable",
        "library": spec.id,
        "kind": "online",
        "source_status": {"reachable": False, "api_base": api_base, "error": error},
    }


# --------------------------------------------------------------------------- #
# refresh (the only download path) + install
# --------------------------------------------------------------------------- #
def install(
    selection_or_id: str,
    *,
    force: bool = False,
    root: str | Path | None = None,
    **overrides: Any,
) -> list[dict[str, Any]]:
    """Resolve a purpose/id selection and materialize each via :func:`refresh`."""
    results: list[dict[str, Any]] = []
    for library_id in registry.resolve_selection(selection_or_id):
        results.append(refresh(library_id, force=force, root=root, **overrides))
    return results


def refresh(
    library_id: str,
    *,
    force: bool = False,
    root: str | Path | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Materialize or update a single library. The only place that downloads.

    Returns a status dict (``cached`` | ``up_to_date`` | ``updated`` |
    ``downloaded`` | ``completed`` | ``skipped`` | ``manual_source_required``).
    """
    spec = registry.get(library_id)
    if spec.kind is Kind.PARAMETERIZED:
        return {
            **status(library_id, root=root),
            "reason": "Parameterized libraries are materialized through the owning capability operation, such as prs.import_scoring_file.",
        }
    if spec.is_online:
        return {"status": "skipped", "library": spec.id, "reason": "online source; nothing to download"}
    freshness = spec.freshness
    if freshness is Freshness.HTTP_VALIDATORS and spec.transform is Transform.GUNZIP_FAIDX:
        return _refresh_gunzip_faidx(spec, force=force, root=root)
    if freshness is Freshness.HTTP_VALIDATORS and spec.transform is Transform.XLSX_TO_TSV:
        return _refresh_xlsx_tsv(spec, force=force, root=root)
    if freshness is Freshness.HTTP_VALIDATORS:
        return _refresh_http_files(spec, force=force, root=root)
    if freshness is Freshness.GITHUB_RELEASE_TAG:
        return _refresh_github_release(spec, force=force, root=root, **overrides)
    if freshness is Freshness.PINNED_SHA:
        return _refresh_pinned_sha(spec, force=force, root=root, **overrides)
    if freshness is Freshness.DERIVED:
        return _refresh_derived(spec, force=force, root=root)
    if freshness is Freshness.MANUAL:
        return _refresh_manual(spec, force=force, root=root, **overrides)
    raise ValueError(f"no refresh handler for freshness {freshness!r} on {spec.id}")


_STATUS_RANK = {"downloaded": 4, "updated": 3, "completed": 3, "up_to_date": 2, "cached": 1, "skipped": 0}


def _refresh_http_files(spec: LibrarySpec, *, force: bool, root: str | Path | None) -> dict[str, Any]:
    """Store-the-bytes-as-is libraries (clinvar, hpo, gencc, gencode, encode,
    panglaodb, liftover) — one conditional GET per (url, target)."""
    user_agent = _user_agent(spec)
    files: list[dict[str, Any]] = []
    for url, target_rel in zip(spec.source.urls, spec.targets):
        target = _resolve(target_rel, root)
        target.parent.mkdir(parents=True, exist_ok=True)
        files.append(
            source_fetch.refresh_or_download(
                url,
                target,
                _manifest_path(target),
                expected={"library": spec.id, "source_url": url, "output": str(target)},
                base_payload={"transform": ""},
                force=force,
                refresh=True,
                user_agent=user_agent,
            )
        )
    return _aggregate(spec, files)


def _aggregate(spec: LibrarySpec, files: list[dict[str, Any]]) -> dict[str, Any]:
    if len(files) == 1:
        return {**files[0], "library": spec.id}
    best = max((f.get("status", "cached") for f in files), key=lambda s: _STATUS_RANK.get(s, 0))
    outputs = [f["output"] for f in files if f.get("output")]
    aggregate = {"status": best, "library": spec.id, "files": files}
    if outputs:
        aggregate["output"] = ", ".join(outputs)
    return aggregate


def _refresh_gunzip_faidx(spec: LibrarySpec, *, force: bool, root: str | Path | None) -> dict[str, Any]:
    """Recheck the installed generation and its validators under the writer lock."""
    url = spec.source.urls[0]
    fasta = _resolve(spec.targets[0], root)
    fai = Path(f"{fasta}.fai")
    fasta.parent.mkdir(parents=True, exist_ok=True)
    expected = {"library": spec.id, "source_url": url, "output": str(fasta)}
    result = {"library": spec.id, "output": str(fasta), "fai": str(fai)}
    with transforms.file_lock(fasta.with_name(fasta.name + ".lock")):
        if not force and reference_files.installed_pair(fasta) is not None:
            manifest = read_manifest(_manifest_path(fasta))
            if isinstance(manifest, dict) and all(manifest.get(k) == v for k, v in expected.items()):
                current = source_fetch.remote_is_current(url, source_fetch.recorded_validators(manifest))
                if current is not False:
                    return {**result, "status": "up_to_date" if current else "cached", "file": file_metadata(fasta)}

        releases = fasta.with_name(f".{fasta.name}.releases")
        releases.mkdir(exist_ok=True)
        staged = Path(tempfile.mkdtemp(prefix="release-", dir=releases))
        output = staged / fasta.name
        try:
            compressed = staged / "download.gz"
            index = staged / fai.name
            validators = source_fetch.download(url, compressed, user_agent=_user_agent(spec))
            transforms.gunzip_faidx(compressed, output, index)
            compressed.unlink()
            identical = reference_files.identical_reference(fasta, output)
            published = identical or output
            metadata = {**file_metadata(published), "path": str(fasta)}
            write_manifest(_manifest_path(output), {
                **expected, **validators, "status": "completed", "downloaded_at_utc": utc_now(),
                "fai": str(fai), "file": metadata, "index_sha256": transforms.sha256_file(index),
                "generation": published.parent.name,
            })
            if identical:
                _manifest_path(output).replace(_manifest_path(identical))
            else:
                reference_files.publish(fasta, staged)
        finally:
            if fasta.resolve() != output.resolve():
                shutil.rmtree(staged, ignore_errors=True)
        return {**result, "status": "downloaded", "file": metadata}


def _refresh_xlsx_tsv(spec: LibrarySpec, *, force: bool, root: str | Path | None) -> dict[str, Any]:
    """CellMarker: keep the source XLSX fresh, normalize to the marker TSV only
    when the XLSX actually changed (or the TSV is missing)."""
    url = spec.source.urls[0]
    output = _resolve(spec.targets[0], root)
    output.parent.mkdir(parents=True, exist_ok=True)
    xlsx = output.with_suffix(".source.xlsx")
    source = source_fetch.refresh_or_download(
        url,
        xlsx,
        _manifest_path(xlsx),
        expected={"library": f"{spec.id}-source", "source_url": url, "output": str(xlsx)},
        base_payload={"transform": ""},
        force=force,
        refresh=True,
        user_agent=_user_agent(spec),
    )
    if source.get("status") in {"downloaded", "updated"} or not output.is_file():
        transforms.xlsx_to_tsv(xlsx, output)
        write_manifest(
            _manifest_path(output),
            {
                "library": spec.id,
                "source_url": url,
                "output": str(output),
                "transform": "CellMarker 2.0 human XLSX normalized to Genomi marker-table TSV.",
                "downloaded_at_utc": utc_now(),
                "file": file_metadata(output),
            },
        )
        return {"status": "completed", "library": spec.id, "output": str(output)}
    result = {"status": source.get("status", "cached"), "library": spec.id, "output": str(output)}
    if source.get("freshness"):
        result["freshness"] = source["freshness"]
    if source.get("source_status"):
        result["source_status"] = source["source_status"]
    return result


def _refresh_github_release(
    spec: LibrarySpec, *, force: bool, root: str | Path | None, **overrides: Any
) -> dict[str, Any]:
    """PharmCAT: re-download only when the latest release tag differs from the
    one recorded in the manifest."""
    output = _resolve(spec.targets[0], root)
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = _manifest_path(output)
    base = spec.source.github_releases
    if not base:
        raise ValueError("Missing GitHub releases URL")
    version = overrides.get("pharmcat_version")
    installed_tag = (read_manifest(manifest_path) or {}).get("pharmcat_version") if output.is_file() else None
    url = f"{base}/latest"
    try:
        if version:
            tag = version
        else:
            # GitHub's public latest-release redirect identifies the stable tag
            # without consuming the shared anonymous REST API quota.
            request = urllib.request.Request(url, headers={"User-Agent": _user_agent(spec)}, method="HEAD")
            with urllib.request.urlopen(request, timeout=60) as response:
                location = response.geturl()
            prefix = f"{base}/tag/"
            if not location.startswith(prefix):
                raise ValueError("Unexpected PharmCAT release URL")
            tag = location[len(prefix):]
        if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+){2}(?:-[a-zA-Z0-9.-]+)?", tag):
            raise ValueError("Invalid PharmCAT release tag")
        if installed_tag == tag and not force:
            return {"status": "up_to_date", "library": spec.id, "output": str(output), "pharmcat_version": tag}

        asset = f"pharmcat-{tag[1:]}-all.jar"
        url = f"{base}/download/{tag}/{asset}"
        with tempfile.TemporaryDirectory(dir=output.parent) as staging:
            candidate = Path(staging) / asset
            source_fetch.download(url, candidate, user_agent=_user_agent(spec))
            transforms.verify_executable_jar(candidate)
            candidate.replace(output)
    except (urllib.error.URLError, OSError) as exc:
        if not output.is_file() or force:
            raise
        return {
            "status": "cached",
            "library": spec.id,
            "output": str(output),
            **({"pharmcat_version": installed_tag} if installed_tag else {}),
            "freshness": "source_unavailable" if url == f"{base}/latest" else "download_unavailable",
            "source_status": _source_status(url, exc),
        }
    write_manifest(
        manifest_path,
        {
            "library": spec.id,
            "source_url": url,
            "output": str(output),
            "transform": f"Downloaded {asset} from PharmCAT release {tag}.",
            "pharmcat_version": tag,
            "downloaded_at_utc": utc_now(),
        },
    )
    return {
        "status": "updated" if installed_tag else "completed",
        "library": spec.id,
        "output": str(output),
        "pharmcat_version": tag,
        "pharmcat_asset": asset,
    }


def _tar_compression(url: str) -> str:
    return "bz2" if url.endswith((".tar.bz2", ".tbz2")) else "gz"


def _is_binary_release(spec: LibrarySpec) -> bool:
    return spec.freshness is Freshness.PINNED_SHA and spec.targets[0] == spec.required_paths[0]


def _all_executable(paths: list[Path]) -> bool:
    return all(path.is_file() and path.stat().st_size and os.access(path, os.X_OK) for path in paths)


def _refresh_pinned_sha(
    spec: LibrarySpec, *, force: bool, root: str | Path | None, **overrides: Any
) -> dict[str, Any]:
    """Install a pinned executable release or a directory of panel data."""
    url = spec.source.urls[0]

    platform_reason = _platform_skip_reason(spec)
    if platform_reason:
        return {"status": "not_applicable", "library": spec.id, "version": spec.source.version, "reason": platform_reason}

    if _is_binary_release(spec):
        return _refresh_pinned_binary(spec, url, _required_paths(spec, root), force=force)
    return _refresh_pinned_panel(spec, url, force=force, root=root, **overrides)


def _refresh_pinned_binary(spec: LibrarySpec, url: str, required: list[Path], *, force: bool) -> dict[str, Any]:
    binary, *companions = required
    install_dir = binary.parent
    install_dir.mkdir(parents=True, exist_ok=True)
    manifest = install_dir / "manifest.json"
    expected = {
        "library": spec.id, "binary": str(binary), "version": spec.source.version,
        "source_url": url, "source_sha256": spec.source.sha256,
    }
    receipt = {"library": spec.id, "output": str(binary), "version": spec.source.version}
    with transforms.file_lock(install_dir / ".install.lock"):
        if not force and matching_manifest(manifest, expected) and _all_executable(required):
            return {**receipt, "status": "cached"}
        with tempfile.TemporaryDirectory(dir=install_dir) as tmp:
            stage = Path(tmp)
            tarball = stage / "release.tar"
            source_fetch.download(url, tarball, user_agent=_user_agent(spec))
            if spec.source.sha256:
                transforms.verify_sha256(tarball, spec.source.sha256)
            transforms.extract_named_binary(
                tarball, stage, binary.name, compression=_tar_compression(url),
                companions=tuple(path.name for path in companions),
            )
            write_manifest(stage / manifest.name, {**expected, "downloaded_at_utc": utc_now()})
            for target in [*companions, binary, manifest]:
                (stage / target.name).replace(target)
    return {**receipt, "status": "completed"}


def _refresh_pinned_panel(
    spec: LibrarySpec, url: str, *, force: bool, root: str | Path | None, **overrides: Any
) -> dict[str, Any]:
    from ...capabilities.ancestry import reference_panels

    target = _resolve(spec.targets[0], root)
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest = target / reference_panels.MANIFEST_NAME
    receipt = {"library": spec.id, "manifest_path": str(manifest)}
    with transforms.file_lock(target.with_suffix(".lock")):
        if not force and reference_panels.panel_installed("GRCh38", root):
            return {**receipt, "status": "cached"}

        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            staged = Path(tmp) / spec.targets[0]
            if prebuilt := overrides.get("ancestry_panel_dir"):
                source = Path(prebuilt).expanduser()
                missing = [rel.name for rel in spec.required_paths if not (source / rel.name).is_file()]
                if missing:
                    return {"status": "manual_source_required", "library": spec.id,
                            "reason": f"ancestry panel dir missing files: {missing}"}
                staged.mkdir(parents=True)
                for rel in spec.required_paths:
                    shutil.copyfile(source / rel.name, staged / rel.name)
            else:
                source = overrides.get("ancestry_panel_url") or url
                tarball = Path(tmp) / "release.tar"
                source_fetch.download(source, tarball, user_agent=_user_agent(spec))
                if spec.source.sha256 and source == url:
                    transforms.verify_sha256(tarball, spec.source.sha256)
                transforms.extract_flat_tarball(tarball, staged, compression=_tar_compression(source))

            reference_panels.read_panel_tables("GRCh38", tmp)
            target.mkdir(exist_ok=True)
            manifest.unlink(missing_ok=True)
            for rel in spec.required_paths:
                if rel.name != manifest.name:
                    (staged / rel.name).replace(target / rel.name)
            (staged / manifest.name).replace(manifest)
    return {**receipt, "status": "completed", "source": str(source)}


def _refresh_derived(spec: LibrarySpec, *, force: bool, root: str | Path | None) -> dict[str, Any]:
    """A locally-built panel — ensure its inputs are installed, then build it."""
    for dependency in spec.source.derived_from:
        if not status(dependency, root=root)["installed"]:
            refresh(dependency, force=force, root=root)
    from ...capabilities.ancestry.panel_build import build_grch37_panel_from_grch38

    result = build_grch37_panel_from_grch38(force=force, root=root)
    return {**result, "library": spec.id} if isinstance(result, dict) else {"status": "completed", "library": spec.id}


def _refresh_manual(
    spec: LibrarySpec, *, force: bool, root: str | Path | None, **overrides: Any
) -> dict[str, Any]:
    """User-supplied source (MSigDB, AlphaGenome AVI) — link/copy/download from an
    override or env, else report that a manual source is required (never errors in-process)."""
    output = _resolve(spec.targets[0], root)
    if spec.id == "alphagenome-avi-grch38":
        from .avi_install import refresh_avi

        return refresh_avi(spec, output, force=force, **overrides)
    if output.is_file() and not force:
        return {"status": "cached", "library": spec.id, "output": str(output)}
    source_path = overrides.get("msigdb_gmt") or os.environ.get("GENOMI_MSIGDB_HALLMARK_GMT")
    source_url = overrides.get("msigdb_gmt_url") or os.environ.get("GENOMI_MSIGDB_HALLMARK_GMT_URL")
    output.parent.mkdir(parents=True, exist_ok=True)
    if source_url:
        source_fetch.download(source_url, output, user_agent=_user_agent(spec))
        _write_manual_manifest(spec, output, source_url, "Downloaded from user-supplied MSigDB export URL.")
        return {"status": "completed", "library": spec.id, "output": str(output)}
    if source_path:
        source = Path(source_path).expanduser()
        if not source.is_file():
            return {"status": "manual_source_required", "library": spec.id, "reason": f"source does not exist: {source}"}
        shutil.copyfile(source, output)
        _write_manual_manifest(spec, output, str(source), "Copied from user-supplied MSigDB Hallmark GMT export.")
        return {"status": "completed", "library": spec.id, "output": str(output)}
    return {
        "status": "manual_source_required",
        "library": spec.id,
        "reason": "msigdb-hallmark requires --msigdb-gmt / --msigdb-gmt-url or GENOMI_MSIGDB_HALLMARK_GMT[_URL].",
        "install_command": _install_command_for_spec(spec),
    }


def _write_manual_manifest(
    spec: LibrarySpec, output: Path, source: str, transform: str, *, extra: dict[str, Any] | None = None
) -> None:
    payload: dict[str, Any] = {
        "library": spec.id,
        "source_url": source,
        "output": str(output),
        "transform": transform,
        "downloaded_at_utc": utc_now(),
    }
    if extra:
        payload.update(extra)
    write_manifest(_manifest_path(output), payload)
