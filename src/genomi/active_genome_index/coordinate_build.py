"""Coordinate checks for operations that consume a selected index without liftover."""

import re
from collections.abc import Iterable

from ..coordinates import chromosome_key
from ..runtime.liftover import normalize_build
from ..runtime.primary_sequences import PRIMARY
from ..runtime.static_dependencies import (
    contig_attributes,
    infer_genome_build_from_metadata,
    is_assembly_url,
    primary_contig_length,
)

_PRIMARY_BY_M5 = {
    checksum: (chrom, length)
    for assembly in PRIMARY.values()
    for chrom, (length, checksum) in assembly.items()
}


class ContigBounds:
    """Resolve inclusive window limits once for a source or retained VCF header."""

    def __init__(self, header: Iterable[str], build: str | None):
        self.genome_build = build
        self._lengths: dict[str, int] = {}
        self._checksums: dict[str, set[str]] = {}
        self._last: tuple[str, int | None, int | None] | None = None
        for line in header:
            if not line.startswith("##contig=<"):
                continue
            attrs = contig_attributes(line)
            name, length = attrs.get("ID"), attrs.get("length")
            if not name:
                continue
            key = chromosome_key(name)
            for attribute in ("md5", "MD5", "M5"):
                checksum = attrs.get(attribute)
                if checksum and checksum != ".":
                    self._checksums.setdefault(key, set()).add(checksum.lower())
            if length is None:
                continue
            size = int(length) if length.isdecimal() else 0
            if size < 1 or self._lengths.setdefault(key, size) != size:
                raise ValueError("Invalid or conflicting VCF contig lengths.")

    def exclusion(self, chrom: str, end: int) -> str | None:
        # Indexed scans spend long runs on one contig. Retain only the last
        # spelling on this header, without sharing bounds between sources.
        limits = self._last
        if limits is None or limits[0] != chrom:
            key = chromosome_key(chrom)
            length = self._lengths.get(key)
            primary = primary_contig_length(chrom, self.genome_build)
            # hg19 can carry an explicitly declared, older mitochondrial sequence
            # (NC_001807). Its length does not identify the nuclear assembly.
            if key == "MT" and self.genome_build == "GRCh37" and length == 16571:
                primary = None
            self._last = limits = (chrom, length, primary)
        _, length, primary = limits
        if length is not None and end > length:
            return "outside_declared_contig"
        if primary is not None and end > primary:
            return "outside_assembly_contig"
        return None

    def span_exclusion(self, chrom: str, start: int, end: int, ref: str | None = None) -> str | None:
        """Check a closed interval, including any REF beyond the indexed sample span.

        An uncarried ALT may have only its anchor indexed. The literal REF
        must still fit on the contig before the row can establish a genotype.
        """
        if start < 1 or end < start:
            return "invalid_coordinate"
        end = max(end, start + len(ref) - 1) if ref else end
        return self.exclusion(chrom, end) or ("invalid_coordinate" if end >= 2**31 else None)


def require_matching_contig(
    chrom: str, headers: Iterable[ContigBounds], *, chain_length: int | None = None
) -> None:
    """Compare only explicit declarations for the contig being joined.

    The same assembly label can cover distinct mitochondrial sequences.
    Missing declarations supply no evidence for or against identity.
    """
    key = chromosome_key(chrom)
    lengths: set[int] = set()
    checksums: set[str] = set()
    for header in headers:
        if key in header._lengths:
            lengths.add(header._lengths[key])
        for checksum in header._checksums.get(key, ()):
            checksums.add(checksum)
            if known := _PRIMARY_BY_M5.get(checksum):
                declared = PRIMARY.get(header.genome_build, {}).get(key)
                if known[0] != key or (declared and declared[1] != checksum):
                    raise ValueError(f"VCF contig checksum disagrees with the assembly or chromosome for {chrom}.")
                lengths.add(known[1])
    if len(lengths) > 1 or len(checksums) > 1:
        raise ValueError(f"Conflicting VCF contig lengths or checksums for {chrom}.")
    if chain_length is not None and lengths - {chain_length}:
        raise ValueError(f"Conflicting chain and VCF contig lengths for {chrom}.")


class AgiBuildMismatch(ValueError):
    def __init__(self, requested: str, actual: str):
        self.requested = requested
        self.actual = actual
        super().__init__(
            "Requested genome build differs from the selected Active Genome Index."
        )


def require_agi_build(requested: str | None, actual: str | None) -> str | None:
    if not actual or actual == "auto":
        return requested
    if (
        requested
        and requested != "auto"
        and normalize_build(requested) != normalize_build(actual)
    ):
        raise AgiBuildMismatch(requested, actual)
    return actual


_DECLARATION = re.compile(r"^#+\s*(genome[ _-]build|hmpos[ _-]build|assembly|genome)\s*[:=]\s*(.*)$", re.I)
_REFERENCE = re.compile(r"^#+\s*reference(?:Info)?\s*[:=]\s*(.*)$", re.I)
_TRACK_BUILD = re.compile(r'(?:^|\s)db\s*=\s*(?:"([^"]*)"|(\S+))', re.I)


def check_table_build(lines: Iterable[str], build: str, *, harmonized: bool = False) -> str | None:
    """Validate explicit coordinate metadata in TSV comments or BED tracks."""
    fields = {"genome_build": set(), "hmpos_build": set()}
    inferred = None
    for line in lines:
        if is_assembly_url(line):
            continue
        if ref := _REFERENCE.match(line):
            reference = infer_genome_build_from_metadata(["##reference=" + ref[1]])
            require_agi_build(reference, build)
            inferred = inferred or reference
        if match := _DECLARATION.match(line):
            key = match[1].lower().replace(" ", "_").replace("-", "_")
            if key in {"assembly", "genome"}:
                key = "genome_build"
            fields[key].add(match[2].strip().strip('"'))
        if line.startswith(("track ", "browser ")):
            for db in _TRACK_BUILD.finditer(line):
                fields["genome_build"].add(db[1] or db[2] or "")
    if not any(fields.values()):
        return inferred
    names = fields["hmpos_build" if harmonized else "genome_build"]
    if not names:
        raise ValueError("Missing assembly for the selected coordinate columns.")
    for label in names:
        try:
            # Patch releases retain primary assembly coordinates.
            patch = re.fullmatch(r"(GRCh3[78])(?:\.?p[0-9]+|d[0-9]+|dh|lite)", label, re.I)
            if re.fullmatch(r"GC[AF]_[0-9]+\.[0-9]+", label, re.I):
                declared = infer_genome_build_from_metadata(["##assembly=" + label])
                if declared is None:
                    raise ValueError("Unknown assembly accession.")
            else:
                declared = normalize_build(patch[1] if patch else label)
        except ValueError as exc:
            raise ValueError("Unsupported assembly in table header.") from exc
        require_agi_build(declared, build)
        inferred = declared
    return inferred
