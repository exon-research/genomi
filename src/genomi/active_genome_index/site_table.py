"""One-based site tables. Resolve coordinate columns once and preserve every input cell."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ..runtime.liftover import normalize_build
from ..runtime.static_dependencies import infer_genome_build_from_metadata
from .coordinate_build import require_agi_build
from .source_intake.text_io import open_genomic_binary
from .vcf import VcfRecord

_VCF = ("#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO")
_MISSING = {"", ".", "NA"}
_MAX = 2**31 - 1


class Site(NamedTuple):
    fields: list[str]
    chrom: str
    pos: int
    end: int
    ref: str
    alt: str


def _position(value: str, line: int) -> int:
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        pos = int(value)
        if 1 <= pos <= _MAX:
            return pos
    raise ValueError(f"Invalid 1-based coordinate on site table line {line}.")


def _check_build(metadata: list[str], build: str, names: dict[str, str]) -> None:
    declared = infer_genome_build_from_metadata(metadata)
    if declared:
        require_agi_build(declared, build)
    # A harmonized table can also describe a different original assembly.
    # Use the declaration for the actual coordinate pair, never the first header.
    builds = {"genome_build": set(), "hmpos_build": set()}
    for line in metadata:
        key, sep, value = line.lstrip("#").partition("=")
        if sep and key.lower() in builds:
            builds[key.lower()].add(value.strip())
    if not any(builds.values()):
        return
    hm_chrom, hm_pos = names["chrom"] == "hm_chr", names["pos"] == "hm_pos"
    if hm_chrom != hm_pos:
        raise ValueError("Use coordinate columns from the same assembly.")
    labels = builds["hmpos_build" if hm_pos else "genome_build"]
    if not labels:
        raise ValueError("No assembly declaration for the selected coordinate columns.")
    for value in labels:
        try:
            declared = normalize_build(value)
        except ValueError as exc:
            raise ValueError("Unsupported assembly in site table header.") from exc
        require_agi_build(declared, build)


@dataclass(frozen=True)
class Columns:
    header: tuple[str, ...]
    names: dict[str, str]
    indexes: dict[str, int]
    vcf: bool

    @classmethod
    def parse(cls, header: tuple[str, ...], mapping: dict[str, str] | None) -> Columns:
        if not all(name.strip() for name in header) or len(set(header)) != len(header):
            raise ValueError("Supply a site table with unique nonempty column names.")
        vcf = header[0] == "#CHROM"
        if vcf:
            if header != _VCF or mapping is not None:
                raise ValueError("Use a sites-only VCF with eight columns and no column mapping.")
            names = {"chrom": "#CHROM", "pos": "POS", "ref": "REF", "alt": "ALT"}
        elif mapping is not None:
            names = mapping
        else:
            names = {k: k for k in ("chrom", "pos", "end", "ref", "alt") if k in header}
        if not {"chrom", "pos"} <= names.keys() or not set(names.values()) <= set(header):
            raise ValueError("Supply the site table's chrom and pos column names and check the requested fields.")
        if ("ref" in names) != ("alt" in names) or len(set(names.values())) != len(names):
            raise ValueError("Use distinct site columns. Supply ref and alt together for allele comparisons.")
        return cls(header, names, {field: header.index(name) for field, name in names.items()}, vcf)

    def site(self, fields: list[str], line: int) -> Site:
        if len(fields) != len(self.header):
            raise ValueError(f"Unexpected column count on site table line {line}.")
        index = self.indexes
        chrom, pos = fields[index["chrom"]], fields[index["pos"]]
        if not self.vcf and (chrom in _MISSING or pos in _MISSING):
            return Site(fields, chrom, 0, 0, "", "")
        if not chrom or chrom == "." or not chrom.isprintable() or " " in chrom:
            raise ValueError(f"Invalid site contig on line {line}.")
        start = _position(pos, line)
        ref, alt = (fields[index["ref"]], fields[index["alt"]]) if "ref" in index else ("", "")
        end = start + max(1, len(ref)) - 1
        if self.vcf:
            if not ref or ref == "." or not alt:
                raise ValueError(f"Missing VCF allele field on line {line}.")
            info = fields[7]
            if "END=" in info or ("<" in alt and "SVLEN=" in info):
                record = VcfRecord(chrom, start, fields[2], ref, alt, fields[5], fields[6], info, "", "")
                end = record.end
        elif "end" in index:
            end = _position(fields[index["end"]], line)
        if end < start + max(1, len(ref)) - 1 or end > _MAX:
            raise ValueError(f"Invalid site span on line {line}.")
        return Site(fields, chrom, start, end, ref, alt)


class SiteTable:
    """Read and hash exactly the same decompressed bytes in one pass."""

    def __init__(self, path: Path, build: str, mapping: dict[str, str] | None):
        self.path = path
        self.build = build
        self.mapping = mapping
        self.digest = hashlib.sha256()
        self.columns: Columns

    def __iter__(self) -> Iterator[Site]:
        metadata = []
        if not self.path.is_file():
            raise ValueError("Supply a local site table.")
        with open_genomic_binary(self.path) as stream:
            lines = enumerate(stream, 1)
            for _, raw in lines:
                self.digest.update(raw)
                text = raw.decode("utf-8").rstrip("\r\n")
                if not text:
                    continue
                if text.startswith("#") and not text.startswith("#CHROM\t"):
                    metadata.append(text)
                    continue
                self.columns = Columns.parse(tuple(text.split("\t")), self.mapping)
                if not self.columns.vcf and any(s.startswith("##fileformat=VCF") for s in metadata):
                    raise ValueError("Missing sites-only VCF header.")
                _check_build(metadata, self.build, self.columns.names)
                break
            else:
                raise ValueError("Missing site table header.")
            for i, raw in lines:
                self.digest.update(raw)
                if raw.startswith(b"#"):
                    raise ValueError(f"Unexpected header on line {i}.")
                if raw in (b"\n", b"\r\n"):
                    continue
                yield self.columns.site(raw.decode("utf-8").rstrip("\r\n").split("\t"), i)
