"""Content-based genome source detection.

Detection never trusts the file name. A source arrives as bytes — possibly
gzip/bzip2/xz-compressed, possibly inside a zip or tar — and we decide what it
is by peeling those wrappers (see ``text_io``) and reading the *content*:

- binary magic for alignment files (BAM's ``BAM\\x01`` inside its BGZF gzip,
  CRAM's ``CRAM`` magic), then
- the first lines of the decompressed text for VCF/gVCF, FASTQ, and the
  consumer genotype-array exports (23andMe / AncestryDNA / MyHeritage /
  FamilyTreeDNA / Living DNA).

Getting VCF-vs-gVCF or the wrapper wrong silently mis-parses exactly the large
WGS deliverables that are renamed most often, so the file extension is treated
as a hint at best and is never required.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import takewhile
from pathlib import Path

from ...runtime.static_dependencies import infer_genome_build_from_metadata
from ..alignment import paired_fastq_r1_name, paired_fastq_r2_name
from ..reference_quality import sequencing_header
from ..text_io import _open_text_source, archive_member_names, archive_payloads, open_genomic_binary

# How much decompressed payload we decode to classify. Comfortably covers a WGS
# VCF header (contig + INFO/FORMAT lines) plus the first hundreds of records, so
# the gVCF reference-block signature and provider tags are always in range.
_PROBE_BYTES = 256 * 1024


@dataclass(frozen=True)
class SourceDetection:
    source_format: str
    source_kind: str
    reference_build: str | None = None
    member_name: str | None = None
    provider: str | None = None


# Provider tags surfaced for VCF deliverables from named sequencing services.
# Detected from VCF header substrings; informational only — the canonical
# parsing path is still the generic VCF Active Genome Index builder.
_VCF_PROVIDER_SIGNATURES: tuple[tuple[str, str, str], ...] = (
    ("##DRAGENCommandLine=<ID=dragen", "dantelabs", "GRCh37"),
    ("##reference=file:///references/grch37/reference.bin", "dantelabs", "GRCh37"),
    ("MegaBOLT_scheduler", "nebula", "GRCh38"),
)
_NEBULA_SAMPLE_PATTERN = re.compile(r"^NG1[A-Z0-9]+$")

# Decompressed magic bytes for the binary alignment formats.
_BAM_MAGIC = b"BAM\x01"
_CRAM_MAGIC = b"CRAM"


@dataclass(frozen=True)
class _Probe:
    """A peek at a source's decompressed genomic payload."""

    head: bytes
    lines: list[str]
    filenames: tuple[str, ...]


def _probe(source_path: Path, member_name: str | None) -> _Probe:
    with open_genomic_binary(source_path, member_name=member_name) as binary:
        return _content_probe(binary.read(_PROBE_BYTES), source_path, member_name)


def _content_probe(head: bytes, source_path: Path, member_name: str | None) -> _Probe:
    names = (source_path.name, Path(member_name).name) if member_name else (source_path.name,)
    return _Probe(head=head, lines=head.decode("utf-8-sig", "replace").splitlines(), filenames=names)


def _classify_payload(probe: _Probe) -> SourceDetection | None:
    if probe.head.startswith(_BAM_MAGIC):
        return SourceDetection(source_format="bam", source_kind="alignment_reads")
    if probe.head.startswith(_CRAM_MAGIC):
        return SourceDetection(source_format="cram", source_kind="alignment_reads")
    return _classify_vcf(probe) or _classify_fastq(probe) or _classify_consumer_array(probe)


def archive_fastq_pair(payloads: list[str]) -> tuple[str, str] | None:
    """Keep the exact stored path, including any leading ./, for extraction."""
    if len(payloads) != 2:
        return None
    for name in payloads:
        mate = paired_fastq_r2_name(name)
        if mate:
            sibling = name.removesuffix(Path(name).name) + mate
            if sibling in payloads:
                return name, sibling
    return None


def detect_source(source: str | Path) -> SourceDetection:
    """Detect the genome source format from its content.

    Transparently peels gzip/bzip2/xz compression and zip/tar archives, then
    classifies the payload as VCF, gVCF, BAM, paired-end FASTQ, or a raw
    consumer genotype array (23andMe, AncestryDNA, MyHeritage, FamilyTreeDNA,
    Living DNA). Callers do not supply the format; if you already know it, you
    do not need this function.
    """
    source_path = Path(source)
    members = archive_member_names(source_path) if source_path.is_file() else []
    genome_bundle = _detect_genome_bundle(source_path, members)
    if genome_bundle is not None:
        return genome_bundle
    payloads = archive_payloads(source_path, members)
    if len(payloads) > 1:
        pair = archive_fastq_pair(payloads)
        if not pair or not all(_classify_fastq(_probe(source_path, name)) for name in pair):
            raise ValueError("ambiguous_genome_archive")
        return SourceDetection(source_format="fastq", source_kind="paired_reads_input", member_name=pair[0])
    member_name = payloads[0] if payloads else None
    probe = _probe(source_path, member_name)
    detection = _classify_payload(probe)
    if detection is not None:
        if (detection.source_kind == "consumer_genotype_array" and len(probe.head) == _PROBE_BYTES
                and all(not line or line.startswith("#") for line in probe.lines)):
            # A commented column header may identify the vendor before the
            # remaining comments establish the assembly. Stream to the data.
            with _open_text_source(source_path, member_name=member_name) as stream:
                lines = (line.removeprefix("\ufeff") for line in stream)
                comments = takewhile(lambda line: not line.strip() or line.startswith("#"), lines)
                names = probe.filenames if detection.source_format == "ftdna" else ()
                detection = replace(detection, reference_build=_array_reference_build(comments, names))
        if detection.source_format == "fastq" and member_name is not None:
            missing = "R1" if paired_fastq_r1_name(member_name) else "R2"
            raise ValueError(f"FASTQ archive must contain the paired {missing} member.")
        return replace(detection, member_name=member_name)

    if _looks_like_complete_genomics(probe.lines):
        raise ValueError(
            "Complete Genomics var/masterVar file detected. Genomi does not ingest "
            "this format directly yet; use Complete Genomics' cgatools to export a VCF first."
        )

    raise ValueError(
        "Could not detect the genome source type from its content. Supported sources: "
        "genome.computer .genome/1.0 bundles, VCF/gVCF, BAM, CRAM, paired-end FASTQ, and raw genotype exports from 23andMe, "
        "AncestryDNA, MyHeritage, FamilyTreeDNA (Family Finder), and Living DNA — "
        "compressed (gzip/bzip2/xz) or inside a zip/tar archive."
    )


def is_genome_bundle_directory(source_path: Path) -> bool:
    """True for an unpacked genome.computer bundle: the one directory genome source."""

    return (
        source_path.is_dir()
        and (source_path / "manifest.json").is_file()
        and (source_path / "schema.json").is_file()
        and (source_path / "variants.parquet").exists()
    )


def _detect_genome_bundle(source_path: Path, members: list[str]) -> SourceDetection | None:
    if source_path.is_dir():
        manifest_path = source_path / "manifest.json"
        if is_genome_bundle_directory(source_path):
            return SourceDetection(
                source_format="genome",
                source_kind="genome_bundle",
                reference_build=_genome_bundle_build_from_text(manifest_path.read_text(encoding="utf-8", errors="replace")),
                provider="genome.computer",
            )
        return None

    if not members:
        return None
    normalized = {_normalized_archive_member_name(name): name for name in members}
    prefixes = [
        name.removesuffix("manifest.json") for name in normalized
        if name == "manifest.json" or name.endswith(".genome/manifest.json")
    ]
    bundles = [
        prefix for prefix in prefixes
        if prefix + "schema.json" in normalized
        and any(name.startswith(prefix + "variants.parquet/") and name.endswith(".parquet") for name in normalized)
    ]
    if not bundles:
        return None
    if len(bundles) != 1 or len(normalized) != len(members):
        raise ValueError("ambiguous_genome_archive")
    prefix = bundles[0]
    for raw in archive_payloads(source_path, members):
        name = _normalized_archive_member_name(raw)
        if not name.startswith(prefix):
            raise ValueError("ambiguous_genome_archive")
        if not name.endswith(".parquet") and _classify_payload(_probe(source_path, normalized[name])):
            raise ValueError("ambiguous_genome_archive")
    manifest_text = _read_archive_text(source_path, normalized[prefix + "manifest.json"])
    return SourceDetection(
        source_format="genome",
        source_kind="genome_bundle",
        reference_build=_genome_bundle_build_from_text(manifest_text),
        member_name=prefix.rstrip("/") or None,
        provider="genome.computer",
    )


def _normalized_archive_member_name(name: str) -> str:
    return name.replace("\\", "/").lstrip("./")


def _read_archive_text(source_path: Path, member_name: str) -> str:
    try:
        with open_genomic_binary(source_path, member_name=member_name) as handle:
            # An archived manifest is one JSON document. Truncating it
            # could discard its assembly before grouped cache selection.
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _genome_bundle_build_from_text(text: str) -> str | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    build = parsed.get("genome_build") if isinstance(parsed, dict) else None
    return str(build) if build else None


# ---------------------------------------------------------------------------
# VCF / gVCF
# ---------------------------------------------------------------------------


def _classify_vcf(probe: _Probe) -> SourceDetection | None:
    first = next((line for line in probe.lines if line.strip()), "")
    if not first.startswith("##fileformat=VCF"):
        return None
    provider, reference_build = _detect_vcf_provider_lines(probe.lines)
    return SourceDetection(
        source_format="gvcf" if _looks_like_gvcf_lines(probe.lines) else "vcf",
        source_kind="variant_callset",
        reference_build=reference_build,
        provider=provider,
    )


def _looks_like_gvcf_lines(lines: list[str]) -> bool:
    """VCF vs gVCF by content: reference-confidence records, not just ``END=``.

    The only robust gVCF signal is a *data record* whose ALT carries the
    reference-confidence symbol ``<NON_REF>`` (GATK) or ``<*>`` — that is what a
    gVCF reference block is, and it triggers the variants-first two-phase parse.

    Two tempting signals are deliberately rejected as ambiguous:

    - A bare ``END=`` INFO key. CNV (``<DEL>``/``<DUP>``), SV (``<ITX>``), and
      even genotype-array-derived VCFs use ``END=`` for non-reference records.
    - A ``##ALT=<ID=NON_REF...>`` *header* declaration. DRAGEN emits it as
      boilerplate in plain SV callsets that contain no reference blocks at all.

    GATK's ``##GVCFBlock`` header lines remain a reliable gVCF-only signal.
    """
    data_records_seen = 0
    for line in lines:
        if line.startswith("#"):
            if "GVCFBLOCK" in line.upper():
                return True
            continue
        if data_records_seen >= 200:
            break
        fields = line.split("\t")
        if len(fields) >= 5:
            alts = fields[4].upper().split(",")
            if "<NON_REF>" in alts or "<*>" in alts:
                return True
        data_records_seen += 1
    return False


def _detect_vcf_provider_lines(lines: list[str]) -> tuple[str | None, str | None]:
    """Sniff VCF header lines for a known sequencing-service provider tag."""
    # Explicit provider declarations outrank caller and sample-name hints.
    if any(sequencing_header(line) for line in takewhile(lambda line: line.startswith("##"), lines)):
        return ("sequencingdotcom", "GRCh38")
    for line in lines:
        if not line.startswith("#"):
            break
        for signature, provider, reference_build in _VCF_PROVIDER_SIGNATURES:
            if signature in line:
                return (provider, reference_build)
        if line.startswith("#CHROM"):
            # The sample column can be the only Nebula tell when the MegaBOLT
            # path is absent: NG1<kit> sample IDs are Nebula-issued.
            sample = line.split("\t")
            if len(sample) > 9 and _NEBULA_SAMPLE_PATTERN.match(sample[9].strip()):
                return ("nebula", "GRCh38")
            break
    return (None, None)


# ---------------------------------------------------------------------------
# FASTQ
# ---------------------------------------------------------------------------

_NUCLEOTIDE_CHARS = frozenset("ACGTNUacgtnu.-")


def _classify_fastq(probe: _Probe) -> SourceDetection | None:
    records = [line for line in probe.lines if line != ""]
    if len(records) < 4:
        records = probe.lines
    if len(records) < 4:
        return None
    if not records[0].startswith("@"):
        return None
    sequence = records[1].strip()
    if not sequence or any(char not in _NUCLEOTIDE_CHARS for char in sequence):
        return None
    if not records[2].startswith("+"):
        return None
    # Paired-end deliverables are the primary case; bare files resolve the R2
    # sibling at parse time, while archive members are pair-validated before
    # detection advertises FASTQ support.
    return SourceDetection(source_format="fastq", source_kind="paired_reads_input")


# ---------------------------------------------------------------------------
# Consumer genotype arrays (spec-driven, one matcher for all providers)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArraySignature:
    source_format: str
    provider: str | None
    delimiter: str
    header: tuple[str, ...]
    vendor_tokens: tuple[str, ...] = ()
    header_in_comments: bool = False
    accept_rs_data_row: bool = False


# Order matters: providers that share a column header are disambiguated by a
# required vendor token before trying the unbranded Family Finder CSV shape.
_ARRAY_SIGNATURES: tuple[_ArraySignature, ...] = (
    _ArraySignature(
        "23andme", None, "\t", ("rsid", "chromosome", "position", "genotype"),
        vendor_tokens=("23andme",), header_in_comments=True,
    ),
    _ArraySignature(
        "ancestrydna", None, "\t", ("rsid", "chromosome", "position", "allele1", "allele2"),
        vendor_tokens=("ancestrydna", "ancestry.com"), header_in_comments=True,
    ),
    _ArraySignature(
        "livingdna", "livingdna", "\t", ("rsid", "chromosome", "position", "genotype"),
        vendor_tokens=("living dna",), header_in_comments=True, accept_rs_data_row=True,
    ),
    _ArraySignature(
        "genome", "genome", "\t", ("rsid", "chromosome", "position", "genotype"),
        header_in_comments=True,
    ),
    _ArraySignature(
        "myheritage", "myheritage", ",", ("RSID", "CHROMOSOME", "POSITION", "RESULT"),
        vendor_tokens=("myheritage",),
    ),
    _ArraySignature(
        "ftdna", "ftdna", ",", ("RSID", "CHROMOSOME", "POSITION", "RESULT"),
    ),
)

_ASSEMBLY_FIELD = re.compile(
    r"(?:(?:^|(?<![a-z0-9])(?:human|genome|reference|ncbi|based on|uses|using)[ _-]+)(?:assembly(?:[ _-]+build)?|build)"
    r"(?![a-z])\s*(?:is\b|[:=_-])?|^(?:reference(?:info|[ _-]+genome)?|coordinates|genome)\s*[:=])\s*",
    re.I,
)
_BUILD_ALIAS = re.compile(r"(?<![a-z0-9])(grch|ncbi|hg)[ :=_-]*([0-9]{2})(?![a-z0-9])", re.I)
_BUILD_NUMBER = re.compile(r"(?:(?:grch|ncbi|v)\s*)?([0-9]+)(?![a-z0-9])", re.I)
_BUILD_ALTERNATIVE = re.compile(r"\s*(?:or|and|/|,)\s*v?([0-9]{2})\b", re.I)
_FAMILY_FINDER_BUILD = re.compile(r"(?:^|[_-])autosomal[_-]o([0-9]+)(?:[-_.]|$)", re.I)


def _split_columns(text: str, delimiter: str) -> list[str]:
    if delimiter == ",":
        try:
            return next(csv.reader([text]))
        except (StopIteration, csv.Error):
            return []
    return text.split(delimiter)


def _scan_array(lines: list[str], delimiter: str) -> tuple[list[str], list[str] | None, list[str] | None]:
    """Return ``(comments, first_non_comment_row, second_non_comment_row)``.

    The first non-comment row is the column header for most providers, but the
    data row itself for Living DNA exports that carry the header in a comment.
    """
    comments: list[str] = []
    rows: list[list[str]] = []
    for raw in lines:
        text = raw.rstrip("\r\n")
        if not text:
            continue
        if text.startswith("#"):
            comments.append(text)
            continue
        rows.append(_split_columns(text, delimiter))
        if len(rows) >= 2:
            break
    header = rows[0] if rows else None
    first_data = rows[1] if len(rows) > 1 else None
    return comments, header, first_data


def _named_build(label: str) -> str | None:
    try:
        return infer_genome_build_from_metadata(["##reference=" + label])
    except ValueError as exc:
        if str(exc) == "conflicting_genome_build":
            raise
        raise ValueError("unsupported_array_genome_build") from exc


def _array_reference_build(comments: Iterable[str], filenames: tuple[str, ...]) -> str | None:
    builds = set()
    for comment in comments:
        text = _BUILD_ALIAS.sub(
            lambda match: ("hg" if match[1].lower() == "hg" else "GRCh") + match[2],
            comment.lstrip("# ").strip(),
        )
        if re.search(r"\b(?:T2T|CHM13)\b", text, re.I):
            raise ValueError("unsupported_array_genome_build")
        if name := _named_build(text):
            builds.add(name)
        for field in _ASSEMBLY_FIELD.finditer(text):
            value = text[field.end():].lstrip(" \t\"'")
            if number := _BUILD_NUMBER.match(value):
                builds.add("GRCh" + number[1])
                if other := _BUILD_ALTERNATIVE.match(value, number.end()):
                    builds.add("GRCh" + other[1])
            elif not value or not _named_build(value.split()[0]):
                raise ValueError("unsupported_array_genome_build")
    for name in filenames:
        builds.update("GRCh" + number for number in _FAMILY_FINDER_BUILD.findall(name))
    if len(builds) > 1:
        raise ValueError("conflicting_genome_build")
    return next(iter(builds), None)


def _match_array(probe: _Probe, sig: _ArraySignature) -> SourceDetection | None:
    comments, header, _first_data = _scan_array(probe.lines, sig.delimiter)
    if sig.vendor_tokens:
        joined = "\n".join(comments).lower()
        if not any(token in joined for token in sig.vendor_tokens):
            return None

    header_ok = header is not None and tuple(col.strip() for col in header[: len(sig.header)]) == sig.header
    if not header_ok and sig.header_in_comments:
        needle = sig.delimiter.join(sig.header).lower()
        header_ok = any(comment.lstrip("# ").lower().startswith(needle) for comment in comments)
    if not header_ok and sig.accept_rs_data_row and header is not None:
        header_ok = len(header) >= len(sig.header) and header[0].strip().lower().startswith("rs")
    if not header_ok:
        return None

    family_finder = sig.source_format == "ftdna"
    partial_header = header is None and len(probe.head) == _PROBE_BYTES
    declared = None if partial_header else _array_reference_build(comments, probe.filenames if family_finder else ())
    if family_finder and comments and not declared and not any(
        re.search(r"family\s*tree\s*dna|family finder|ftdna", comment, re.I) for comment in comments
    ):
        return None
    return SourceDetection(
        source_format=sig.source_format,
        source_kind="consumer_genotype_array",
        reference_build=declared,
        provider=sig.provider,
    )


def _classify_consumer_array(probe: _Probe) -> SourceDetection | None:
    for sig in _ARRAY_SIGNATURES:
        detection = _match_array(probe, sig)
        if detection is not None:
            return detection
    return None


# ---------------------------------------------------------------------------
# Recognized-but-not-yet-ingestible formats (clear error beats "unknown type")
# ---------------------------------------------------------------------------


def _looks_like_complete_genomics(lines: list[str]) -> bool:
    for raw in lines[:50]:
        text = raw.strip()
        if not text:
            continue
        lowered = text.lower()
        if "#assembly_id" in lowered or "#genome_reference" in lowered or "complete genomics" in lowered:
            return True
        if text.startswith(">") and "varType" in text and "chromosome" in text:
            return True
    return False
