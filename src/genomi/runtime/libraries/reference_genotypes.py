"""Per-score cache of reference-panel genotypes at a score's variants.

The 1000 Genomes 30x phased panel is too large to install, so the genotypes a
score needs are fetched by byte range from the public panel and kept in a
per-score cache. Only the score's public variant positions are requested; the
request does not depend on, or reveal, anyone's genome. Fetching stores each
finished window as it arrives, so an interrupted run resumes where it stopped.
"""

from __future__ import annotations

import json
import re
import shlex
import sqlite3
import time
import urllib.error
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

from ..external import utc_now
from ..paths import prs_reference_genotypes_dir
from ..sqlite_support import connect_readonly_sqlite, connect_sqlite
from . import registry, tabix_range
from .spec import Kind

JsonObject = dict[str, Any]

PANEL_LIBRARY = "1000g-30x-phased-genotypes"
CACHE_LIBRARY = "prs-reference-genotypes"
PANEL_ID = "1000g_30x_grch38_phased"
PANEL_GENOME_BUILD = "GRCh38"
PANEL_CONTIGS = tuple(str(number) for number in range(1, 23))
# One range request per 16 kb window (about 0.3 MB each): past this many score
# variants the transfer stops being a per-score retrieval and needs a local panel.
VARIANT_LIMIT = 5000
FETCH_WORKERS = 8
FETCH_ATTEMPTS = 3
MANIFEST_NAME = "manifest.json"
GENOTYPES_DB_NAME = "genotypes.sqlite"
GENOTYPE_MODEL = "quality_checked_diploid_score_alleles_with_block_minima"
STATE_FOUND = "found"
STATE_NOT_IN_PANEL = "not_in_panel"
STATE_OUTSIDE_PANEL_SCOPE = "outside_panel_scope"
MISSING_DOSAGE = 255
_COMMIT_EVERY_WINDOWS = 16


class PanelSourceUnavailable(RuntimeError):
    """The public panel could not be read; what was already fetched is kept."""

    def __init__(self, source: str, message: str) -> None:
        super().__init__(message)
        self.source = source
        self.message = message


@dataclass(frozen=True)
class VariantRequest:
    """One score variant located on the panel's genome build."""

    variant_index: int
    chrom: str | None
    pos: int | None
    effect_allele: str
    other_allele: str | None


def cache_dir(
    score_id: str,
    genome_build: str,
    *,
    variants_digest: str | None = None,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> Path:
    spec = registry.get(CACHE_LIBRARY)
    if spec.kind is not Kind.PARAMETERIZED:
        raise ValueError(f"{CACHE_LIBRARY} must be a parameterized library")
    default = prs_reference_genotypes_dir(PANEL_ID, score_id, genome_build, root=root)
    if variants_digest is None:
        return default
    if not re.fullmatch(r"[a-f0-9]{64}", variants_digest):
        raise ValueError("Expected the digest of the score variant rows.")
    # An independent copy can reuse the default panel (including partial work)
    # for identical sites. Keep all other copies separate, even if imported first.
    alternate = default / variants_digest
    if alternate.is_dir() or (requires_score_dir and _read_manifest(default).get("variants_digest") != variants_digest):
        return alternate
    return default


def panel_summary() -> JsonObject:
    spec = registry.get(PANEL_LIBRARY)
    return {
        "panel_id": PANEL_ID,
        "title": spec.title,
        "library": spec.id,
        "genome_build": PANEL_GENOME_BUILD,
        "source_urls": {
            "genotype_files": spec.source.api_base,
            "igsr_collection": spec.source.urls[1],
            "publication": spec.source.urls[2],
            "data_terms": spec.source.urls[3],
        },
    }


def panel_file_source(chrom: str) -> str:
    """Where one chromosome's bgzip VCF is read from; its index is the same path plus ``.tbi``."""

    return registry.get(PANEL_LIBRARY).source.urls[0].format(chrom=chrom)


def status(
    *,
    score_id: str,
    genome_build: str,
    variants_digest: str | None = None,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> JsonObject:
    """Cache state for one score in the shape the envelope and callers read."""

    spec = registry.get(CACHE_LIBRARY)
    directory = cache_dir(
        score_id, genome_build, variants_digest=variants_digest, requires_score_dir=requires_score_dir, root=root
    )
    manifest = _read_manifest(directory)
    state = _cache_state(directory, manifest, variants_digest)
    subject = f"the supplied copy of score {score_id}" if requires_score_dir else f"score {score_id}"
    payload: JsonObject = {
        "library": f"{spec.id}:{score_id}",
        "template_library": spec.id,
        "title": f"1000 Genomes reference genotypes for {subject}",
        "kind": spec.kind.value,
        "installed": state == "installed",
        "status": state,
        "genome_build": genome_build,
        "install_libraries": [spec.id],
        "helps": spec.helps,
    }
    if not requires_score_dir:
        payload["install_command"] = _import_command(score_id, genome_build)
    if manifest and state != "stale":
        payload["progress"] = {
            "requested_variant_count": manifest.get("requested_variant_count"),
            "stored_variant_count": _stored_variant_count(directory),
        }
    return payload


def missing_request(
    *,
    score_id: str,
    genome_build: str,
    variants_digest: str | None = None,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> JsonObject:
    status_payload = status(
        score_id=score_id, genome_build=genome_build, variants_digest=variants_digest,
        requires_score_dir=requires_score_dir, root=root,
    )
    return {
        "missing_library": status_payload,
        "ask_user": {
            "question": (
                f"{status_payload['title']} are not in the local cache. Fetch them from the public "
                "1000 Genomes panel now, so this score can be given a z-score and percentile?"
            ),
            **({"install_command": status_payload["install_command"]} if not requires_score_dir else {}),
            "decline_effect": "The score stays a raw weighted sum with no percentile; that is not evidence of low or high risk.",
        },
    }


def manifest(
    score_id: str, genome_build: str, *, variants_digest: str | None = None, root: str | Path | None = None,
) -> JsonObject:
    return _read_manifest(cache_dir(score_id, genome_build, variants_digest=variants_digest, root=root))


def materialize(
    *,
    score_id: str,
    genome_build: str,
    requests: Iterable[VariantRequest],
    variants_digest: str,
    requires_score_dir: bool = False,
    root: str | Path | None = None,
) -> JsonObject:
    """Fetch and store panel genotypes for every request not already stored.

    Raises :class:`PanelSourceUnavailable` when the panel cannot be read; the
    windows stored before the failure stay, and the next call continues from them.
    """

    request_list = list(requests)
    directory = cache_dir(
        score_id, genome_build, variants_digest=variants_digest, requires_score_dir=requires_score_dir, root=root
    )
    existing = _read_manifest(directory)
    state = _cache_state(directory, existing, variants_digest)
    if state == "installed":
        return existing
    if directory.is_dir() and state != "incomplete":
        _remove_cache(directory)
        existing = {}
    directory.mkdir(parents=True, exist_ok=True)
    base_manifest: JsonObject = {
        "library": CACHE_LIBRARY,
        "panel_id": PANEL_ID,
        "panel_genome_build": PANEL_GENOME_BUILD,
        "score_id": score_id,
        "genome_build": genome_build,
        "variants_digest": variants_digest,
        "genotype_model": GENOTYPE_MODEL,
        "requested_variant_count": len(request_list),
        "source": registry.get(PANEL_LIBRARY).source.api_base,
        "started_at": existing.get("started_at") or utc_now(),
        "complete": False,
    }
    _write_manifest(directory, base_manifest)
    with connect_sqlite(directory / GENOTYPES_DB_NAME) as connection:
        _create_tables(connection)
        stored = {int(row[0]) for row in connection.execute("select variant_index from variants")}
        pending = [request for request in request_list if request.variant_index not in stored]
        _fetch_pending(connection, pending)
        counts = {
            str(state): int(count)
            for state, count in connection.execute("select state, count(*) from variants group by state")
        }
        sample_count = int(connection.execute("select count(*) from samples").fetchone()[0])
    final_manifest = {
        **base_manifest,
        "complete": True,
        "completed_at": utc_now(),
        "sample_count": sample_count,
        "found_variant_count": counts.get(STATE_FOUND, 0),
        "not_in_panel_variant_count": counts.get(STATE_NOT_IN_PANEL, 0),
        "outside_panel_scope_variant_count": counts.get(STATE_OUTSIDE_PANEL_SCOPE, 0),
    }
    _write_manifest(directory, final_manifest)
    return final_manifest


def load_dosages(
    *,
    score_id: str,
    genome_build: str,
    variant_indexes: Iterable[int],
    variants_digest: str | None = None,
    root: str | Path | None = None,
) -> JsonObject:
    """Sample ids and the effect-allele dosage row of each requested variant found in the panel."""

    import numpy as np

    directory = cache_dir(score_id, genome_build, variants_digest=variants_digest, root=root)
    if _cache_state(directory, _read_manifest(directory), variants_digest) != "installed":
        raise ValueError("Reference genotypes for the requested score variants are unavailable.")
    wanted = sorted({int(index) for index in variant_indexes})
    with connect_sqlite(directory / GENOTYPES_DB_NAME) as connection:
        samples = [str(row[0]) for row in connection.execute("select sample_id from samples order by sample_index")]
        connection.execute("create temp table wanted_variants (variant_index integer primary key)")
        connection.executemany("insert into wanted_variants(variant_index) values (?)", [(index,) for index in wanted])
        rows = connection.execute(
            """
            select v.variant_index, v.dosages
            from variants v inner join wanted_variants w on w.variant_index = v.variant_index
            where v.state = ?
            order by v.variant_index
            """,
            (STATE_FOUND,),
        ).fetchall()
    return {
        "samples": samples,
        "dosages": {int(row[0]): np.frombuffer(row[1], dtype=np.uint8) for row in rows},
    }


def _fetch_pending(connection: sqlite3.Connection, pending: list[VariantRequest]) -> None:
    by_chrom: dict[str, dict[int, list[VariantRequest]]] = {}
    outside: list[VariantRequest] = []
    for request in pending:
        chrom = _bare_chrom(request.chrom)
        if chrom not in PANEL_CONTIGS or request.pos is None:
            outside.append(request)
            continue
        by_chrom.setdefault(chrom, {}).setdefault(tabix_range.window_of(request.pos), []).append(request)
    _store(connection, [(request.variant_index, STATE_OUTSIDE_PANEL_SCOPE, None, None, None) for request in outside])
    connection.commit()
    user_agent = registry.USER_AGENT
    for chrom in sorted(by_chrom, key=int):
        source = panel_file_source(chrom)
        try:
            contig_name, contig_windows = _contig_windows(source, chrom, user_agent=user_agent)
            _store_or_check_samples(connection, _sample_ids(source, user_agent=user_agent), source)
        except (urllib.error.URLError, TimeoutError, OSError, tabix_range.TabixRangeError) as exc:
            raise PanelSourceUnavailable(source, str(exc)) from exc
        sample_count = int(connection.execute("select count(*) from samples").fetchone()[0])
        windows = sorted(by_chrom[chrom].items())

        def fetch(item: tuple[int, list[VariantRequest]]) -> list[tuple[int, str, str | None, str | None, bytes | None]]:
            window, window_requests = item
            span = tabix_range.window_range(contig_windows, contig_name, window)
            lines = _read_lines_with_retry(source, span, user_agent=user_agent) if span is not None else []
            return _match_window(window_requests, lines, sample_count)

        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            try:
                for count, rows in enumerate(pool.map(fetch, windows), start=1):
                    _store(connection, rows)
                    if count % _COMMIT_EVERY_WINDOWS == 0:
                        connection.commit()
            except (urllib.error.URLError, TimeoutError, OSError, tabix_range.TabixRangeError) as exc:
                connection.commit()
                pool.shutdown(wait=True, cancel_futures=True)
                raise PanelSourceUnavailable(source, str(exc)) from exc
        connection.commit()


def _read_lines_with_retry(source: str, span: tabix_range.WindowRange, *, user_agent: str) -> list[bytes]:
    delay = 1.0
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            return tabix_range.read_window_lines(source, span, user_agent=user_agent)
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == FETCH_ATTEMPTS:
                raise
            time.sleep(delay)
            delay *= 2
    return []


def _contig_windows(source: str, chrom: str, *, user_agent: str) -> tuple[str, tabix_range.ContigWindows]:
    contigs = tabix_range.parse_tabix_index(tabix_range.read_all(f"{source}.tbi", user_agent=user_agent))
    for name in (f"chr{chrom}", chrom):
        if name in contigs:
            return name, contigs[name]
    raise tabix_range.TabixRangeError(f"panel index has no contig for chromosome {chrom}")


def _sample_ids(source: str, *, user_agent: str) -> list[str]:
    for line in reversed(tabix_range.read_header_lines(source, user_agent=user_agent)):
        if line.startswith("#CHROM"):
            return line.split("\t")[9:]
    raise tabix_range.TabixRangeError("panel VCF header has no #CHROM line")


def _store_or_check_samples(connection: sqlite3.Connection, sample_ids: list[str], source: str) -> None:
    if not sample_ids or not _unique_samples(sample_ids):
        raise tabix_range.TabixRangeError("panel VCF requires a unique ID for every sample")
    stored = [str(row[0]) for row in connection.execute("select sample_id from samples order by sample_index")]
    if not stored:
        connection.executemany(
            "insert into samples(sample_index, sample_id) values (?, ?)",
            list(enumerate(sample_ids)),
        )
        connection.commit()
        return
    if stored != sample_ids:
        raise tabix_range.TabixRangeError(f"panel sample order differs between chromosome files at {source}")


def _match_window(
    requests: list[VariantRequest],
    lines: list[bytes],
    sample_count: int,
) -> list[tuple[int, str, str | None, str | None, bytes | None]]:
    import numpy as np

    wanted = {(_bare_chrom(r.chrom), r.pos) for r in requests}
    records: dict[tuple[str, int], list[tuple[str, list[str], np.ndarray | None]]] = {}
    for line in lines:
        if not line or line.startswith(b"#"):
            continue
        fields = line.split(b"\t", 9)
        if len(fields) < 5:
            continue
        try:
            pos = int(fields[1])
        except ValueError:
            continue
        locus = (_bare_chrom(fields[0].decode("ascii", errors="replace")), pos)
        if locus not in wanted:
            continue
        alts = fields[4].decode("ascii", errors="replace").upper().split(",")
        literal = [i for i, alt in enumerate(alts) if re.fullmatch("[ACGT]+", alt)]
        if not literal:
            continue
        # Keep unusable literal rows. Silently dropping one can turn a
        # sibling ALT into reference copies in a split multi-allelic site.
        dosages = None
        if len(fields) == 10 and fields[6] in (b"PASS", b"."):
            dosages = _alt_dosages(fields[9], sample_count, len(alts), fmt=fields[8])
        if len(literal) != len(alts):
            # Decode the original GT indexes before dropping uncalled symbolic alleles.
            if dosages is not None:
                if any(dosages[i].any() for i in range(len(alts)) if i not in literal):
                    dosages = None
                else:
                    dosages = dosages[literal]
            alts = [alts[i] for i in literal]
        records.setdefault(locus, []).append((fields[3].decode("ascii", errors="replace").upper(), alts, dosages))
    rows: list[tuple[int, str, str | None, str | None, bytes | None]] = []
    for request in requests:
        resolved = _effect_dosage(request, records.get((_bare_chrom(request.chrom), request.pos), []))
        if resolved is None:
            rows.append((request.variant_index, STATE_NOT_IN_PANEL, None, None, None))
            continue
        ref, alt, dosage = resolved
        rows.append((request.variant_index, STATE_FOUND, ref, alt, dosage.astype(np.uint8).tobytes()))
    return rows


def _effect_dosage(
    request: VariantRequest,
    records: list[tuple[str, list[str], np.ndarray | None]],
) -> tuple[str, str, np.ndarray] | None:
    """Per-sample dosage of the score's effect allele, matched on the forward strand like the personal genome."""

    import numpy as np

    effect = request.effect_allele.upper()
    other = (request.other_allele or "").upper()
    if not records or effect == other:
        return None
    ref = records[0][0]
    if not re.fullmatch("[ACGT]+", ref):
        return None
    by_alt: dict[str, np.ndarray] = {}
    for record_ref, alts, dosages in records:
        if record_ref != ref:
            return None
        if dosages is None or np.any(dosages == MISSING_DOSAGE) or ref in alts or len(set(alts)) != len(alts):
            return None
        for alt, counts in zip(alts, dosages, strict=True):
            # Each retained term must be usable for every panel sample.
            # A listed third allele matters only when someone carries it.
            if other and alt not in {effect, other} and counts.any():
                return None
            if alt in by_alt and not np.array_equal(by_alt[alt], counts):
                return None
            by_alt[alt] = counts
    if (effect != ref and effect not in by_alt) or (other and other != ref and other not in by_alt):
        return None
    total = np.sum(list(by_alt.values()), axis=0, dtype=np.int64)
    # A pair of ALTs leaves no room for a REF copy in any sample.
    if np.any(total > 2) or (other and ref not in {effect, other} and np.any(total != 2)):
        return None
    if effect == ref:
        return ref, other or min(by_alt), 2 - total
    return ref, effect, by_alt[effect]


def _alt_dosages(
    genotype_text: bytes, sample_count: int, alt_count: int, *, fmt: bytes = b"GT",
) -> np.ndarray | None:
    """Rows of per-sample dosage, one row per ALT allele; None when the row is not diploid GT for every sample."""

    import numpy as np

    if fmt == b"GT" and alt_count == 1 and len(genotype_text) == 4 * sample_count - 1:
        raw = np.frombuffer(genotype_text, dtype=np.uint8)
        first, separators, second = raw[0::4], raw[1::4], raw[2::4]
        if (
            np.all(raw[3::4] == ord("\t"))
            and np.all((separators == ord("/")) | (separators == ord("|")))
            and np.all((first == 48) | (first == 49))
            and np.all((second == 48) | (second == 49))
        ):
            return ((first == 49).astype(np.uint8) + (second == 49).astype(np.uint8)).reshape(1, sample_count)
    if fmt != b"GT":
        from ...active_genome_index.filtering import is_passing_call
        from ...active_genome_index.sample_fields import format_keys, parse_sample, sample_metrics

        try:
            layout = fmt.decode("ascii")
            keys = format_keys(layout)
            if keys[0] != "GT":
                return None
            for sample in genotype_text.decode("ascii").split("\t"):
                if "FT" in keys and not is_passing_call("PASS", parse_sample(layout, sample)):
                    return None
                gt, depth, quality = sample_metrics(layout, sample, allele_count=alt_count + 1)
                if depth == 0 or (quality == 0 and gt and not gt.strip("0/|")):
                    return None
        except ValueError:
            return None
    elif b":" in genotype_text:
        return None
    fields = genotype_text.split(b"\t")
    if len(fields) != sample_count:
        return None
    dosages = np.zeros((alt_count, sample_count), dtype=np.uint8)
    for sample_index, field in enumerate(fields):
        alleles = field.split(b":", 1)[0].replace(b"/", b"|").split(b"|")
        if len(alleles) != 2:
            return None
        for allele in alleles:
            if allele == b".":
                dosages[:, sample_index] = MISSING_DOSAGE
                break
            if not allele.isdigit():
                return None
            try:
                allele_index = int(allele)
            except ValueError:
                return None
            if allele_index > alt_count:
                return None
            if allele_index > 0:
                dosages[allele_index - 1, sample_index] += 1
    return dosages


def _create_tables(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        create table if not exists samples (
          sample_index integer primary key,
          sample_id text not null
        );
        create table if not exists variants (
          variant_index integer primary key,
          state text not null,
          ref text,
          alt text,
          dosages blob
        );
        """
    )


def _store(connection: sqlite3.Connection, rows: list[tuple[int, str, str | None, str | None, bytes | None]]) -> None:
    connection.executemany(
        "insert or replace into variants(variant_index, state, ref, alt, dosages) values (?, ?, ?, ?, ?)",
        rows,
    )


def _unique_samples(ids: list[str]) -> bool:
    return len(set(ids)) == len(ids) and all(isinstance(value, str) and value.strip() not in {"", "."} for value in ids)


def _valid_cache_rows(connection: sqlite3.Connection, manifest: JsonObject) -> bool:
    """Validate every stored dosage before using or resuming a per-score panel."""
    requested = manifest.get("requested_variant_count")
    if not isinstance(requested, int) or not 0 <= requested <= VARIANT_LIMIT:
        return False
    samples = []
    for index, sample_id in connection.execute("select sample_index, sample_id from samples order by sample_index"):
        if index != len(samples):
            return False
        samples.append(sample_id)
    if not _unique_samples(samples):
        return False
    counts: Counter[str] = Counter()
    for index, state, blob in connection.execute("select variant_index, state, dosages from variants"):
        if not 0 <= index < requested:
            return False
        if state == STATE_FOUND:
            if not samples or not isinstance(blob, bytes) or len(blob) != len(samples):
                return False
            # Removing all diploid dosages must leave no missing codes or other bytes.
            if blob.translate(None, b"\x00\x01\x02"):
                return False
        elif state not in {STATE_NOT_IN_PANEL, STATE_OUTSIDE_PANEL_SCOPE} or blob is not None:
            return False
        counts[state] += 1
    if not manifest.get("complete"):
        return True
    return (
        counts.total() == requested and len(samples) == manifest.get("sample_count")
        and counts[STATE_FOUND] == manifest.get("found_variant_count")
        and counts[STATE_NOT_IN_PANEL] == manifest.get("not_in_panel_variant_count")
        and counts[STATE_OUTSIDE_PANEL_SCOPE] == manifest.get("outside_panel_scope_variant_count")
    )


def _cache_state(directory: Path, manifest_payload: JsonObject, variants_digest: str | None) -> str:
    if not manifest_payload or not (directory / GENOTYPES_DB_NAME).exists():
        return "not_installed"
    if manifest_payload.get("genotype_model") != GENOTYPE_MODEL:
        return "stale"
    if variants_digest is not None and manifest_payload.get("variants_digest") != variants_digest:
        return "stale"
    try:
        with connect_readonly_sqlite(directory / GENOTYPES_DB_NAME) as connection:
            if not _valid_cache_rows(connection, manifest_payload):
                return "stale"
    except sqlite3.DatabaseError:
        return "stale"
    if not manifest_payload.get("complete"):
        return "incomplete"
    return "installed"


def _stored_variant_count(directory: Path) -> int:
    db_path = directory / GENOTYPES_DB_NAME
    if not db_path.exists():
        return 0
    try:
        with connect_sqlite(db_path) as connection:
            return int(connection.execute("select count(*) from variants").fetchone()[0])
    except sqlite3.DatabaseError:
        return 0


def _read_manifest(directory: Path) -> JsonObject:
    path = directory / MANIFEST_NAME
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_manifest(directory: Path, payload: JsonObject) -> None:
    path = directory / MANIFEST_NAME
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _remove_cache(directory: Path) -> None:
    for name in (MANIFEST_NAME, GENOTYPES_DB_NAME, f"{GENOTYPES_DB_NAME}-journal", f"{GENOTYPES_DB_NAME}-wal", f"{GENOTYPES_DB_NAME}-shm"):
        path = directory / name
        if path.exists():
            path.unlink()


def _bare_chrom(chrom: str | None) -> str:
    text = str(chrom or "").strip()
    return text[3:] if text.lower().startswith("chr") else text


def _import_command(score_id: str, genome_build: str) -> str:
    params = {"pgs_id": score_id, "genome_build": genome_build}
    return f"genomi call prs.import_reference_genotypes --params {shlex.quote(json.dumps(params, separators=(',', ':')))}"

