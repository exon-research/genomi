from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..runtime.external import file_metadata, matching_manifest, utc_now, write_manifest
from ..runtime.handoff import evidence_context
from .active_genome_index import (
    connect,
    ensure_active_genome_index_complete,
    read_header_from_active_genome_index,
)
from .agi_info import InfoReader
from .export_phase import ExportPhase
from .filtering import passing_call_sql
from .vcf_info import format_vcf_info

PRIMARY_CONTIGS_GRCH38 = tuple([str(number) for number in range(1, 23)] + ["X", "Y", "MT"])
PRIMARY_CONTIGS_GRCH38_WITH_ALIASES = tuple(
    [str(number) for number in range(1, 23)]
    + ["X", "Y", "MT"]
    + [f"chr{number}" for number in range(1, 23)]
    + ["chrX", "chrY", "chrM", "chrMT"]
)
EXPORT_VARIANTS_WRITER_VERSION = "export-variants-v4-member-phase"


def export_variants(
    agi_path: str | Path,
    output_path: str | Path,
    *,
    pass_only: bool = True,
    variants_only: bool = True,
    primary_contigs_only: bool = False,
    contigs: list[str] | None = None,
    chrom_style: str = "input",
    max_records: int | None = None,
    progress_every: int | None = None,
    progress: Callable[[int], None] | None = None,
    sanitize_metadata: bool = False,
    combined_phase_as_ps: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    agi_path = Path(agi_path)
    output_path = Path(output_path)
    if output_path.suffix == ".gz":
        raise ValueError("export writes plain VCF; use .vcf output, then normalize through genomi call genomi.parse_source")
    if chrom_style not in {"input", "no-chr", "chr"}:
        raise ValueError("chrom_style must be one of: input, no-chr, chr")
    ensure_active_genome_index_complete(agi_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    selected_contigs = _selected_contigs(primary_contigs_only=primary_contigs_only, contigs=contigs)
    filters = {
        "variants_only": variants_only,
        "pass_only": pass_only,
        "primary_contigs_only": primary_contigs_only,
        "contigs": selected_contigs,
        "chrom_style": chrom_style,
        "max_records": max_records,
        "sanitize_metadata": sanitize_metadata,
        "combined_phase_as_ps": combined_phase_as_ps,
    }
    manifest_path = f"{output_path}.genomi-manifest.json"
    cache_expected = {
        "step": "export-variants",
        "writer_version": EXPORT_VARIANTS_WRITER_VERSION,
        "agi_path": file_metadata(agi_path),
        "filters": filters,
    }
    if not force:
        cached = matching_manifest(manifest_path, cache_expected, required_paths=[output_path])
        if cached is not None:
            return {
                "status": "cached",
                "agi_path": str(agi_path),
                "output": str(output_path),
                "manifest_path": manifest_path,
                "candidate_records": cached.get("candidate_records"),
                "exported_records": cached.get("exported_records"),
                "filters": cached.get("filters"),
                "evidence_context": evidence_context(
                    "static",
                    reason="Exported VCF records can be normalized or matched against static evidence sources.",
                ),
            }

    with connect(agi_path) as connection:
        candidate_records, exported_records = _write_variant_vcf(
            connection,
            output_path,
            pass_only=pass_only,
            variants_only=variants_only,
            max_records=max_records,
            selected_contigs=selected_contigs,
            chrom_style=chrom_style,
            sanitize_metadata=sanitize_metadata,
            combined_phase_as_ps=combined_phase_as_ps,
            progress_every=progress_every,
            progress=progress,
        )

    manifest = {
        "step": "export-variants",
        "writer_version": EXPORT_VARIANTS_WRITER_VERSION,
        "created_at_utc": utc_now(),
        "agi_path": file_metadata(agi_path),
        "output": file_metadata(output_path),
        "filters": filters,
        "candidate_records": candidate_records,
        "exported_records": exported_records,
    }
    write_manifest(manifest_path, manifest)
    return {
        "status": "completed",
        "agi_path": str(agi_path),
        "output": str(output_path),
        "manifest_path": manifest_path,
        "candidate_records": candidate_records,
        "exported_records": exported_records,
        "filters": manifest["filters"],
        "evidence_context": evidence_context(
            "static",
            reason="Exported VCF records can be normalized or matched against static evidence sources.",
        ),
    }


def _selected_contigs(*, primary_contigs_only: bool, contigs: list[str] | None) -> list[str] | None:
    selected: list[str] | None = None
    if primary_contigs_only:
        selected = list(PRIMARY_CONTIGS_GRCH38_WITH_ALIASES)
    if contigs:
        explicit = [contig for item in contigs for contig in item.split(",") if contig]
        selected = explicit if selected is None else [contig for contig in selected if contig in set(explicit)]
    return selected


def _export_rows(
    connection: sqlite3.Connection,
    *,
    pass_only: bool,
    variants_only: bool,
    contigs: list[str] | None,
    max_records: int | None,
    multiple_samples: bool,
) -> tuple[int | None, sqlite3.Cursor]:
    passing = passing_call_sql(connection) if pass_only else "1"
    clauses = [passing]
    params: list[Any] = []
    if variants_only:
        clauses.append("is_variant = 1")
    if contigs:
        placeholders = ", ".join("?" for _ in contigs)
        clauses.append(f"chrom in ({placeholders})")
        params.extend(contigs)
    where = " and ".join(clauses)
    # Uncapped exports count each selected line as it is written. Avoid
    # decoding every sample's FT a second time just to compute the count.
    candidates = None
    if max_records is not None:
        count_sql = f"select count(distinct offset) from records where {where}"
        candidates = int(connection.execute(count_sql, params).fetchone()[0])
        params.append(max_records)

    # Qualify and limit source lines using the same sample for FT and ALT.
    # Restore passing sibling calls (including reference calls) at each chosen
    # offset. The writer fills failed samples' original columns with dots.
    if multiple_samples and (variants_only or max_records is not None):
        offsets = f"select offset from records where {where}"
        if max_records is not None:
            offsets += " group by offset order by min(chrom_sort), min(pos), offset limit ?"
        where = f"offset in ({offsets}) and {passing}"
    sql = f"""
        select offset, chrom, chrom_sort, pos, rsid, ref, alt, qual, filter, info,
               format, sample, sample_index
        from records where {where}
        order by chrom_sort, pos, offset, sample_index
    """
    if max_records is not None and not multiple_samples:
        sql += " limit ?"
    return candidates, connection.execute(sql, params)


def _write_variant_vcf(
    connection: sqlite3.Connection,
    output_path: Path,
    *,
    pass_only: bool,
    variants_only: bool,
    max_records: int | None,
    selected_contigs: list[str] | None,
    chrom_style: str,
    sanitize_metadata: bool,
    combined_phase_as_ps: bool,
    progress_every: int | None,
    progress: Callable[[int], None] | None,
) -> tuple[int, int]:
    # Synthesize each VCF record from the index's structured columns — no
    # reopening of the canonical bgzip. Rows are ordered by (chrom_sort, pos,
    # offset, sample_index); consecutive rows sharing an offset are one source
    # record (multi-sample), recombined in sample-index order.
    exported = 0
    decode = InfoReader(connection)
    header = read_header_from_active_genome_index(connection)
    phase = ExportPhase.for_index(connection, scalar_only=combined_phase_as_ps)
    if phase is not None:
        header = phase.header(header)
    # #CHROM POS ID REF ALT QUAL FILTER INFO [FORMAT sample...] — 8 fixed columns,
    # then FORMAT at index 8 and one column per declared sample from index 9 on.
    sample_count = max(0, len(header.columns) - 9)
    candidates, rows = _export_rows(
        connection,
        pass_only=pass_only,
        variants_only=variants_only,
        contigs=selected_contigs,
        max_records=max_records,
        multiple_samples=sample_count > 1,
    )
    with output_path.open("w", encoding="utf-8") as output:
        _write_header(
            header,
            output,
            pass_only=pass_only,
            selected_contigs=selected_contigs,
            chrom_style=chrom_style,
            sanitize_metadata=sanitize_metadata,
        )
        current_offset: object = object()
        group: list[sqlite3.Row] = []

        def flush() -> int:
            if not group:
                return 0
            output.write(_synthesize_record_line(group, chrom_style, sample_count, decode, phase) + "\n")
            return 1

        for row in rows:
            if row["offset"] != current_offset and group:
                exported += flush()
                if progress is not None and progress_every is not None and exported % progress_every == 0:
                    progress(exported)
                group = []
            current_offset = row["offset"]
            group.append(row)
        exported += flush()
    return (exported if candidates is None else candidates), exported


def _synthesize_record_line(
    group: list[sqlite3.Row], chrom_style: str, sample_count: int, decode: InfoReader, phase: ExportPhase | None,
) -> str:
    first = group[0]
    chrom = _transform_chrom(str(first["chrom"]), chrom_style)
    rsid = first["rsid"] if first["rsid"] not in (None, "") else "."
    alt = first["alt"] if first["alt"] not in (None, "", ".") else "."
    qual = first["qual"] if first["qual"] not in (None, "") else "."
    info = format_vcf_info(decode(first["info"]))
    fmt = first["format"] if first["format"] not in (None, "") else None
    fields = [
        chrom,
        str(first["pos"]),
        str(rsid),
        str(first["ref"]),
        str(alt),
        str(qual),
        str(first["filter"]),
        info,
    ]
    # When the header declares samples, every data line must carry FORMAT plus
    # exactly one column per declared sample. Place each stored sample row by its
    # sample_index and fill any sample that is absent at this offset — e.g. a
    # reference call coalesced into a gVCF block elsewhere — with the VCF
    # missing-value token so the row width always matches the #CHROM header.
    if sample_count > 0:
        fields.append(str(fmt) if fmt is not None else "GT")
        by_index = {
            int(row["sample_index"]): str(row["sample"])
            for row in group
            if row["sample"] not in (None, "")
        }
        fields.extend(by_index.get(index, ".") for index in range(sample_count))
        if phase is not None:
            fields[8], fields[9] = phase.call(first["offset"], fields[8], fields[9])
    elif fmt is not None:
        # Header declares FORMAT but no sample columns (rare); preserve FORMAT and
        # any per-row sample values in stored order without padding.
        fields.append(str(fmt))
        fields.extend(str(row["sample"]) for row in group if row["sample"] not in (None, ""))
    return "\t".join(fields)


def _write_header(
    header: Any,
    output: Any,
    *,
    pass_only: bool,
    selected_contigs: list[str] | None,
    chrom_style: str,
    sanitize_metadata: bool = False,
) -> None:
    # Emit the header reconstructed from the structured index
    # (source_header_lines), never the canonical/source.
    header_lines = [*list(header.meta), "\t".join(header.columns)]
    emitted_contigs: set[str] = set()
    for line in header_lines:
        if sanitize_metadata and line.startswith("##"):
            line = _sanitize_metadata_line(line)
        if line.startswith("##contig=<ID="):
            line = _transform_contig_header_line(line, chrom_style)
            contig = _contig_id_from_header_line(line)
            if contig is not None:
                if contig in emitted_contigs:
                    continue
                emitted_contigs.add(contig)
        if line.startswith("#CHROM"):
            output.write("##genomiExport=variants\n")
            output.write(f"##genomiExportPassOnly={json.dumps(pass_only)}\n")
            output.write(f"##genomiExportContigs={json.dumps(selected_contigs)}\n")
            output.write(f"##genomiExportChromStyle={json.dumps(chrom_style)}\n")
        output.write(line + "\n")


def _sanitize_metadata_line(line: str) -> str:
    # PharmCAT's bundled pgkb vcf-parser feeds each metadata value into
    # String.replaceAll as the *replacement* string, where Java treats every
    # backslash as an escape introducer. Any backslash in a ## line — including
    # the VCF-spec-valid \" / \\ escapes that bcftools writes into FILTER/INFO
    # Descriptions — therefore throws "character to be escaped is missing" and
    # aborts the whole parse. Bare quotes parse cleanly, and a properly escaped
    # \\ still crashes the parser, so dropping backslashes (not spec-unescaping)
    # is the transform that makes the header readable by the strict parser.
    if "\\" not in line:
        return line
    return line.replace("\\", "")


def _transform_record_line(line: str, chrom_style: str) -> str:
    if chrom_style == "input":
        return line
    chrom, separator, rest = line.partition("\t")
    if not separator:
        return line
    return f"{_transform_chrom(chrom, chrom_style)}{separator}{rest}"


def _transform_contig_header_line(line: str, chrom_style: str) -> str:
    if chrom_style == "input":
        return line
    prefix = "##contig=<ID="
    if not line.startswith(prefix):
        return line
    rest = line[len(prefix) :]
    contig, separator, suffix = rest.partition(",")
    if not separator:
        contig = rest.rstrip(">")
        suffix = ">"
    return f"{prefix}{_transform_chrom(contig, chrom_style)}{separator}{suffix}"


def _contig_id_from_header_line(line: str) -> str | None:
    prefix = "##contig=<ID="
    if not line.startswith(prefix):
        return None
    rest = line[len(prefix) :]
    return rest.split(",", 1)[0].rstrip(">")


def _transform_chrom(chrom: str, chrom_style: str) -> str:
    if chrom_style == "input":
        return chrom
    if chrom_style == "no-chr":
        if chrom.startswith("chr"):
            stripped = chrom[3:]
            return "MT" if stripped == "M" else stripped
        return chrom
    if chrom.startswith("chr"):
        return chrom
    if chrom == "MT":
        return "chrM"
    return f"chr{chrom}"
