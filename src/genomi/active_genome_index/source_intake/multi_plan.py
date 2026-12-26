"""Admission and path-independent identity of a multi-file intake."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re

from ...runtime.paths import expand_user_path, genomi_data_root
from ...runtime.liftover import normalize_build
from ...runtime.static_dependencies import _BUILD_REFERENCE_TOKENS, _BUILD_BY_CHROMOSOME_1_LENGTH
from ..identity import source_content_sha256
from .arrays import SUPPORTED_CONSUMER_ARRAY_FORMATS
from .detection import SourceDetection, detect_source
from ..text_io import archive_member_names, open_genomic_binary, _member_is_junk


@dataclass(repr=False)
class Member:
    path: Path
    detection: SourceDetection
    digest: str
    role: str
    pair: str = ""
    sample: str | None = None
    build: str | None = None
    contigs: dict = field(default_factory=dict)
    ordinal: int = 0
    mixed: bool = False
    fingerprint: dict = field(default_factory=dict)
    read_comparison: dict = field(default_factory=dict)
    read_signature: dict = field(default_factory=dict)
    shared_depth_member: int | None = None
    read_panel: Path | None = None

    def key(self):
        return self.role, self.digest, self.pair, self.detection.source_format

    def descriptor(self):
        return {"path": str(self.path), "role": self.role, **({"pair": self.pair} if self.pair else {})}


def _inspect_vcf(item: Member) -> None:
    builds = set()
    with open_genomic_binary(item.path, member_name=item.detection.member_name) as stream:
        for raw in stream:
            line = raw.decode("utf-8").rstrip()
            if line.startswith(("##reference=", "##referenceInfo=", "##assembly=")):
                for name, tokens in _BUILD_REFERENCE_TOKENS.items():
                    if any(t in line.lower() for t in tokens):
                        builds.add(name)
            if line.startswith("##contig=<"):
                props = dict(re.findall(r"(\w+)=([^,>]+)", line[10:]))
                name = props.get("ID", "").removeprefix("chr")
                length = int(props.get("length", 0))
                if name == "1" and length in _BUILD_BY_CHROMOSOME_1_LENGTH:
                    builds.add(_BUILD_BY_CHROMOSOME_1_LENGTH[length])
                if name and length:
                    signature = length, props.get("md5", props.get("M5", "")).lower()
                    if item.contigs.setdefault(name, signature) != signature:
                        raise ValueError("conflicting_contig_dictionary")
            if line.startswith("#CHROM"):
                columns = line.split("\t")
                if len(columns) != 10:
                    raise ValueError("single_sample_required")
                item.sample = columns[-1]
                break
        else:
            raise ValueError("missing_vcf_header")
        kinds = set()
        for raw in stream:
            if raw.startswith(b"#"):
                raise ValueError("unexpected_vcf_header")
            if not raw.strip():
                continue
            kinds.add(record_role(raw))
        if not kinds:
            raise ValueError("empty_or_malformed_callset")
        detected = "small_calls" if "small_calls" in kinds else (
            "structural" if "structural" in kinds else "copy_number"
        )
        if item.role and item.role != detected:
            raise ValueError("member_role_mismatch")
        item.role = detected
        item.mixed = detected == "small_calls" and len(kinds) > 1
    if len(builds) > 1:
        raise ValueError("conflicting_genome_build")
    item.build = next(iter(builds), None)


def record_role(raw):
    if raw.count(b"\t") != 9:
        raise ValueError("malformed_vcf_record")
    if not any(token in raw for token in (b"<", b"SVTYPE=", b"[", b"]", b"CN")):
        return "small_calls"
    return event_role(raw.decode().rstrip("\r\n").split("\t")) or "small_calls"


def event_role(fields):
    alt, info, fmt = fields[4], fields[7], fields[8]
    if "CN" in fmt.split(":") or "SVTYPE=CNV" in info or alt.startswith("<CN"):
        return "copy_number"
    if ("SVTYPE=" in info or "[" in alt or "]" in alt or
            any(x.startswith("<") and x not in ("<NON_REF>", "<*>") for x in alt.split(","))):
        return "structural"
    return None


def plan(source, requested, *, prior_build=None, reanalysis=False):
    members = source.get("members")
    minimum = 1 if prior_build or reanalysis else 2
    if (not isinstance(members, list) or len(members) < minimum
            or set(source) - {"members", "confirm_same_sample", "base_agi_snapshot_id"}
            or bool(prior_build) != ("base_agi_snapshot_id" in source)
            or not isinstance(source.get("confirm_same_sample", False), bool)):
        raise ValueError("invalid_multi_source")
    unique = {}
    contigs = {}
    builds = {prior_build} if prior_build else set()
    if requested and requested != "auto":
        builds.add(normalize_build(requested))
    for entry in members:
        if not isinstance(entry, dict) or set(entry) - {"path", "role", "pair"} or not entry.get("path"):
            raise ValueError("invalid_member")
        path = expand_user_path(entry["path"]).resolve(strict=True)
        det = detect_source(path)
        fmt = det.source_format
        if det.member_name and fmt != "genome":
            payloads = [
                name for name in archive_member_names(path)
                if not _member_is_junk(name) and not name.lower().endswith((".tbi", ".csi", ".bai", ".crai", ".md5"))
            ]
            if len(payloads) != (2 if fmt == "fastq" else 1):
                raise ValueError("ambiguous_genome_archive")
        item = Member(path, det, source_content_sha256(path), entry.get("role", ""), entry.get("pair", ""))
        if fmt in ("vcf", "gvcf"):
            _inspect_vcf(item)
        else:
            if fmt in SUPPORTED_CONSUMER_ARRAY_FORMATS:
                expected = "array"
                item.build = det.reference_build or "GRCh37"
            elif fmt == "genome":
                expected = "genome"
                item.build = det.reference_build
            elif fmt in {"bam", "cram"}:
                expected = "alignment"
            elif fmt == "fastq":
                expected = "reads_1" if det.member_name else item.role
                if not expected:
                    match = re.search(r"[._-]R?([12])(?:_001)?\.(?:fastq|fq)(?:\.gz)?$", path.name, re.I)
                    if match:
                        expected = "reads_" + match[1]
                if expected not in ("reads_1", "reads_2"):
                    raise ValueError("explicit_read_direction_required")
            else:
                raise ValueError("unsupported_member")
            if item.role and item.role != expected:
                raise ValueError("member_role_mismatch")
            item.role = expected
        if item.pair and (fmt != "fastq" or not isinstance(item.pair, str)):
            raise ValueError("invalid_read_pair")
        if item.build:
            builds.add(normalize_build(item.build))
        elif requested == "auto" and fmt not in ("bam", "cram", "fastq"):
            raise ValueError("genome_build_required")
        for name, (length, md5) in item.contigs.items():
            old, digest = contigs.get(name, (length, ""))
            if old != length or (md5 and digest and digest != md5):
                raise ValueError("contig_dictionary_mismatch")
            contigs[name] = length, md5 or digest
        if unique.setdefault(item.digest, item).key() != item.key():
            raise ValueError("duplicate_member_role_mismatch")
    if len(unique) < minimum:
        raise ValueError("distinct_members_required")
    if len(builds) != 1 or not builds.issubset({"GRCh37", "GRCh38"}):
        raise ValueError("genome_build_mismatch" if builds else "genome_build_required")
    items = sorted(unique.values(), key=Member.key)
    for i, item in enumerate(items):
        item.ordinal = i
    reads = [m for m in items if m.role.startswith("reads_") and not m.detection.member_name]
    for pair in {m.pair for m in reads}:
        if sorted(m.role for m in reads if m.pair == pair) != ["reads_1", "reads_2"]:
            raise ValueError("incomplete_or_ambiguous_read_pair")
    return items, builds.pop()


def manifest_digest(items, build, reference_digest, *, base_snapshot=None, read_panel=None):
    return _manifest_digest([m.key() for m in items], build, reference_digest, base_snapshot, read_panel)


def verify_registered_manifest(doc, agi_id, agi_members):
    """Bind a relocation to the approved index without reopening the other original files."""
    formats = {m["digest"]: m["format"] for m in agi_members}
    source = doc["source"]
    keys = [(m["role"], digest, m.get("pair", ""), formats[digest])
            for m, digest in zip(source["members"], doc["digests"], strict=True)]
    key = _manifest_digest(keys, doc["build"], doc.get("reference_digest"),
                           source.get("base_agi_snapshot_id"), doc.get("read_panel"))
    if "multi-sha256-" + key != agi_id:
        raise ValueError("manifest_identity_changed")


def _manifest_digest(keys, build, reference_digest, base_snapshot, read_panel):
    key = [build, reference_digest, keys]
    if base_snapshot:
        key.append(base_snapshot)
    if read_panel is not None:
        # Moving originals reserializes the manifest. Keep the stored field order
        # stable and bind every declared method, including how sites were selected.
        required = ("cftr", "secondary_findings", "clinvar")
        fields = (*required, "projection", "selection")
        if (not isinstance(read_panel, dict) or not set(required) <= read_panel.keys()
                or read_panel.keys() - fields):
            raise ValueError("invalid_read_panel_key")
        key.append({name: read_panel[name] for name in fields if name in read_panel})
    return hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()


def load_multi_source(path: Path) -> dict:
    """Rebuild only a registry-owned manifest. Never dispatch arbitrary JSON paths."""
    path = Path(path).resolve(strict=True)
    if (path.name != "members.json" or path.parent.parent != genomi_data_root().resolve()
            or not re.fullmatch(r"multi-sha256-[a-f0-9]{64}", path.parent.name)):
        raise ValueError("unregistered_manifest")
    doc = json.loads(path.read_text())
    source = doc["source"]
    parent = source.get("base_agi_snapshot_id")
    items, build = plan(source, doc["build"], prior_build=doc["build"] if parent else None)
    key = manifest_digest(items, build, doc.get("reference_digest"), base_snapshot=parent,
                          read_panel=doc.get("read_panel"))
    if "multi-sha256-" + key != path.parent.name:
        raise ValueError("manifest_identity_changed")
    return source
