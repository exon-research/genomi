"""Genome-build resolution utilities.

ClinVar/reference-FASTA materialization, freshness tracking, and the FASTA
gunzip+faidx transform now live in the central library manager
(``genomi.runtime.libraries``); only build inference/normalization remains here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from ..active_genome_index.vcf import VcfHeader, read_header
from ..coordinates import chromosome_key
from .primary_sequences import PRIMARY


def resolve_genome_build(vcf: str | Path, requested: str | None) -> str:
    return resolve_vcf_build(vcf, requested)[0]


def resolve_vcf_build(vcf: str | Path, requested: str | None) -> tuple[str, str]:
    """Resolve coordinates and retain the basis for the decision at intake."""
    value = (requested or "auto").strip()
    if value.lower() not in {"", "auto"}:
        return _normalize_genome_build(value), "explicit"
    inferred = infer_genome_build_from_vcf(vcf)
    return (inferred, "header") if inferred else ("GRCh38", "assumed")


def genome_build_is_assumed(vcf: str | Path, requested: str | None) -> bool:
    """Return whether the input needs the fallback assembly."""
    return resolve_vcf_build(vcf, requested)[1] == "assumed"


def infer_genome_build_from_vcf(vcf: str | Path) -> str | None:
    header = _read_vcf_header_for_build_inference(vcf)
    if header is None:
        return None
    return _infer_genome_build_from_header(header)


def _read_vcf_header_for_build_inference(vcf: str | Path) -> VcfHeader | None:
    try:
        return read_header(vcf)
    except Exception:
        pass
    try:
        from ..active_genome_index.text_io import open_genomic_binary

        meta: list[str] = []
        with open_genomic_binary(Path(vcf)) as handle:
            while True:
                line = handle.readline()
                if not line:
                    return None
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                if text.startswith("##"):
                    meta.append(text)
                    continue
                if text.startswith("#CHROM"):
                    return VcfHeader(meta=meta, columns=text.split("\t"))
                return None
    except Exception:
        return None


_BUILD_REFERENCE_TOKENS = {
    "GRCh37": ("grch37", "hg19", "b37", "hs37", "hs37d5", "g1k.37", "g1k_v37", "assembly19"),
    "GRCh38": ("grch38", "hg38", "b38", "hs38", "hs38dh", "hs38d1", "assembly38"),
}
# Primary chromosome lengths in the GRCh37 and GRCh38 sequence dictionaries.
# A chromosome name alone, or the shared mitochondrial sequence, cannot
# distinguish these assemblies. A chromosome-specific export may omit chr1.
_PRIMARY_LENGTHS = {
    key: (record[0], PRIMARY["GRCh38"][key][0])
    for key, record in PRIMARY["GRCh37"].items() if key != "MT"
}
_BUILD_BY_CHROMOSOME_1_LENGTH = dict(zip(_PRIMARY_LENGTHS["1"], ("GRCh37", "GRCh38"), strict=True))
_OTHER_HUMAN_BUILD = re.compile(
    r"(?<![a-z0-9])(?:grch(?!37|38)[0-9]{2}|hg(?!19|38)[0-9]{2}|mm[0-9]{1,2}|(?:t2t[-_])?chm13(?:v[0-9.]+)?)(?![a-z0-9])",
    re.IGNORECASE,
)
_REFERENCE_PATTERNS = {
    build: re.compile(
        r"(?<![a-z0-9])(?:" + re.escape(build) + r"(?:p[0-9]+|d[0-9]+|dh|lite)|"
        + "|".join(map(re.escape, tokens)) + r")(?![a-z0-9])",
        re.IGNORECASE,
    )
    for build, tokens in _BUILD_REFERENCE_TOKENS.items()
}
_ASSEMBLY_ACCESSION = re.compile(r"(?<![a-z0-9])GC([AF])_000001405\.([0-9]+)(?![a-z0-9])", re.I)
_VCF_KEY = re.compile(r"\s*([\w.-]+)\s*=\s*")


def vcf_attributes(body: str) -> tuple[list[tuple[str, str]], bool]:
    """Read top-level VCF attributes without promoting text inside lists or quotes."""
    pairs = []
    i = 0
    while i < len(body):
        key = _VCF_KEY.match(body, i)
        if key is None:
            return pairs, False
        start = i = key.end()
        quoted = False
        depth = 0
        while i < len(body):
            char = body[i]
            if quoted and char == "\\":
                i += 2
                continue
            if char == '"':
                if not depth and not quoted and i != start:
                    return pairs, False
                quoted = not quoted
            elif not quoted:
                if char == "[":
                    if not depth and i != start:
                        return pairs, False
                    depth += 1
                elif char == "]":
                    if not depth:
                        return pairs, False
                    depth -= 1
                elif not depth:
                    if char == ",":
                        break
                    if char == ">" or (body[start] in '["' and not char.isspace()):
                        return pairs, False
            i += 1
        if i == start or quoted or depth:
            return pairs, False
        pairs.append((key[1], body[start:i].rstrip()))
        if i == len(body):
            return pairs, True
        i += 1
    return pairs, False


def contig_attributes(line: str) -> dict[str, str]:
    """Extract attributes from a VCF contig line, preserving quoted commas."""
    pairs, complete = vcf_attributes(line.removeprefix("##contig=<").removesuffix(">"))
    if not complete or not line.endswith(">") or len(dict(pairs)) != len(pairs):
        raise ValueError("Invalid VCF contig metadata.")
    return {k: v.strip('"') for k, v in pairs}


def primary_contig_length(chrom: str, build: str | None) -> int | None:
    """Return an inclusive bound only where the assembly defines the contig."""
    # Unlike assembly inference, a bounds check can use equal lengths in both builds.
    record = PRIMARY.get(build, {}).get(chromosome_key(chrom))
    return record[0] if record is not None else None


def outside_primary_contig(chrom: str, end: int, build: str | None) -> bool:
    length = primary_contig_length(chrom, build)
    return length is not None and end > length


def _infer_genome_build_from_header(header: VcfHeader) -> str | None:
    return infer_genome_build_from_metadata(header.meta)


def is_assembly_url(line: str) -> bool:
    """A VCF assembly URL locates alternate contig sequences for breakpoints."""
    return bool(re.match(r'^##assembly=\s*"?[a-z][a-z0-9+.-]*://', line, re.I))


def infer_genome_build_from_metadata(lines: Iterable[str]) -> str | None:
    """Require concordance across reference names and primary sequence lengths."""
    builds = set()
    for line in lines:
        if is_assembly_url(line):
            continue
        if line.startswith(("##reference=", "##referenceInfo=", "##assembly=")):
            label = line.partition("=")[2]
        elif line.startswith("##contig=<"):
            attrs = contig_attributes(line)
            label = attrs.get("assembly", "")
            chrom = attrs.get("ID", "").removeprefix("chr")
            lengths = _PRIMARY_LENGTHS.get(chrom)
            if lengths:
                for build, length in zip(("GRCh37", "GRCh38"), lengths, strict=True):
                    if attrs.get("length", "").lstrip("0") == str(length):
                        builds.add(build)
        else:
            continue
        # Bare numbers identify an assembly only as the entire label. A path,
        # accession or filename can contain unrelated version numbers.
        label = label.strip().strip('"')
        if _OTHER_HUMAN_BUILD.search(label):
            raise ValueError("unsupported_genome_build")
        # NCBI's GenBank and RefSeq versions differ for the same GRC assembly.
        # Bound both ranges to published releases through GRCh38.p14.
        for series, version in _ASSEMBLY_ACCESSION.findall(label):
            first, split, last = (1, 15, 29) if series.upper() == "A" else (13, 26, 40)
            if not first <= int(version) <= last:
                raise ValueError("unsupported_genome_build")
            builds.add("GRCh37" if int(version) < split else "GRCh38")
        if label in {"37", "38"}:
            builds.add(_normalize_genome_build(label))
        builds.update(build for build, pattern in _REFERENCE_PATTERNS.items() if pattern.search(label))
    if len(builds) > 1:
        raise ValueError("conflicting_genome_build")
    return next(iter(builds), None)


def _normalize_genome_build(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in {"grch37", "hg19", "37"}:
        return "GRCh37"
    if normalized in {"grch38", "hg38", "38"}:
        return "GRCh38"
    raise ValueError(f"unsupported genome build for static dependencies: {value}")
