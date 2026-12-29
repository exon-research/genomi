"""The small, positive list of index metadata that travels across devices."""

from __future__ import annotations

import hashlib
import json
import re

from .._agi_schema import SCHEMA_VERSION
from ..identity import AGI_SNAPSHOT_METADATA_FIELDS, mint_agi_snapshot_identity
from ..indexed_vcf import format_declarations
from ..source_intake import SUPPORTED_SOURCE_FORMATS
from ..source_intake.sample_identity import portable_label
from ..vcf import VcfHeader
from .container import digest, require

_INDEX_FIELDS = {
    "active_genome_index_build_status", "active_genome_index_complete",
    "active_genome_index_started_at", "active_genome_index_completed_at",
    "variants_complete", "reference_complete", "include_reference", "max_records",
    "source_format", "source_kind", "provider", "array_row_version", "bundle_row_version",
    "agi_alignment_contigs", "agi_alignment_sample", "agi_alternate_block_ranges", "agi_phase_ranges",
    "members", "identity_check", "agi_parent_snapshot_id", "reference_content_sha256", "agi_read_signatures",
}
_REGISTRY_FIELDS = {
    "agi_source_format", "agi_source_kind", "agi_source_provider",
    "agi_member_digests", "agi_mate_digest", "agi_archive_sha256",
}
_PORTABLE_FIELDS = _INDEX_FIELDS | _REGISTRY_FIELDS | set(AGI_SNAPSHOT_METADATA_FIELDS) | {
    "header", "agi_origin_snapshot_id", "agi_origin_artifact_sha256",
}
# Command lines and free-form provenance in VCF headers commonly contain paths.
_HEADER_KEYS = {
    "fileformat", "fileDate", "source", "reference", "assembly", "contig",
    "INFO", "FORMAT", "FILTER", "ALT", "PipelineVersion", "dataSourceType",
    "dataAnalysisProvider", "referenceInfo", "genomiSourceFormat", "genomiSourceKind",
}
_PATH = re.compile(r"""(?:^|[\s=:,"'<>])(?:file:|/|[a-zA-Z]:[\\/]|\\\\)""")


def portable_header(header: VcfHeader) -> VcfHeader:
    meta = []
    for line in header.meta:
        if line[2:].partition("=")[0] not in _HEADER_KEYS:
            continue
        if not _PATH.search(line):
            meta.append(line)
            continue
        # Dropping a PS declaration would turn text or ambiguous IDs into
        # integers. Keep each declaration, including duplicates, without
        # copying descriptions or arbitrary attribute values into the backup.
        fields = format_declarations([line])
        if "PS" in fields:
            number, dtype = fields["PS"] or ("", "")
            if (not re.fullmatch(r"[0-9]+|[.ARGPM]|L[ARG]", number)
                    or dtype not in {"String", "Integer", "Float", "Character"}):
                # An unreadable declaration must still block scalar links.
                number, dtype = ".", "String"
            meta.append(f'##FORMAT=<ID=PS,Number={number},Type={dtype},Description="Phase set">')
    return VcfHeader(meta, [*header.columns[:9], *(portable_label(s) for s in header.samples)])


def _revision(data: dict) -> str:
    # Bind this revision to its original pin, member identities and archive.
    fields = data.keys() - set(AGI_SNAPSHOT_METADATA_FIELDS)
    encoded = json.dumps({key: data[key] for key in fields}, sort_keys=True, allow_nan=False)
    return hashlib.sha256(b"genomi-portable\0" + encoded.encode()).hexdigest()


def portable_metadata(original: dict, run: dict, header: VcfHeader) -> dict:
    data = {
        **{key: original[key] for key in _INDEX_FIELDS if key in original},
        **{key: run[key] for key in _REGISTRY_FIELDS if run.get(key) is not None},
        "agi_origin_snapshot_id": original["agi_snapshot_id"],
        "agi_origin_artifact_sha256": run["agi_artifact_sha256"],
        "header": header.to_dict(),
    }
    if "agi_alignment_sample" in data:
        data["agi_alignment_sample"] = portable_label(data["agi_alignment_sample"])
    return {**data, **mint_agi_snapshot_identity(
        source_content_sha256=digest(original["source_content_sha256"]),
        genome_build=original["genome_build"],
        schema_version=SCHEMA_VERSION,
        build_revision=_revision(data),
    )}


def validate_metadata(data: dict, header: VcfHeader, *, multi: bool) -> None:
    require(data.keys() <= _PORTABLE_FIELDS, "unexpected_backup_metadata")
    require(data.get("max_records") is None and len(header.samples) <= 1, "complete_snapshot_required")
    require(data["header"] == header.to_dict() and header == portable_header(header), "invalid_backup_header")
    for key in ("provider", "source_kind", "source_format", "agi_source_provider",
                "agi_source_kind", "genome_build"):
        if data.get(key) is not None:
            require(re.fullmatch(r"[\w .+-]{1,128}", data[key]), "invalid_backup_metadata")
    require(re.fullmatch(r"agi-snapshot-sha256-[a-f0-9]{64}", data["agi_origin_snapshot_id"]))
    require(data["agi_origin_snapshot_id"] != data["agi_snapshot_id"])
    require(data["agi_build_revision"] == _revision(data), "backup_provenance_mismatch")
    digest(data["source_content_sha256"])
    digest(data["agi_origin_artifact_sha256"])
    if "agi_alignment_sample" in data:
        sample = data["agi_alignment_sample"]
        require(isinstance(sample, str) and sample == portable_label(sample), "invalid_backup_metadata")
    if "reference_content_sha256" in data:
        digest(data["reference_content_sha256"])
    if "agi_parent_snapshot_id" in data:
        require(re.fullmatch(r"agi-snapshot-sha256-[a-f0-9]{64}", data["agi_parent_snapshot_id"]))
    fmt = data["agi_source_format"]
    require(fmt in SUPPORTED_SOURCE_FORMATS | {"multi"} and multi == (fmt == "multi"))
    members = data["agi_member_digests"]
    require(isinstance(members, list) and members and members == sorted({digest(d) for d in members}),
            "invalid_backup_members")
    mate = data.get("agi_mate_digest")
    if mate:
        require(fmt == "fastq" and digest(mate) in members, "invalid_read_pair")
    if not multi:
        require(len(members) == (2 if mate else 1), "invalid_backup_members")
        if fmt not in {"bam", "cram", "fastq"}:
            require(members == [data["source_content_sha256"]], "invalid_backup_members")
    if "agi_archive_sha256" in data:
        digest(data["agi_archive_sha256"])
