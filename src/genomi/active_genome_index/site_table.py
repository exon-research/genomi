"""One-based site tables. Resolve coordinate columns once and preserve every input cell."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ..runtime.static_dependencies import infer_genome_build_from_metadata
from .coordinate_build import check_table_build, require_agi_build
from .text_io import open_genomic_binary
from .vcf import reference_end

_VCF = ("#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO")
_MISSING = {"", ".", "NA"}
_MAX = 2**31 - 1


class Site(NamedTuple):
    fields: list[str]
    chrom: str
    pos: int
    end: int
    alleles: tuple[str, str] | None


def _position(value: str, line: int) -> int:
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        pos = int(value)
        if 1 <= pos <= _MAX:
            return pos
    raise ValueError(f"Invalid 1-based coordinate on site table line {line}.")


def check_site_build(metadata: list[str], build: str, names: dict[str, str]) -> None:
    declared = infer_genome_build_from_metadata(metadata)
    if declared:
        require_agi_build(declared, build)
    # A harmonized table can also describe a different original assembly.
    # Use the declaration for the actual coordinate pair, never the first header.
    chrom = names["chrom"].strip().lower()
    pos = names["pos"].strip().lower()
    if (chrom == "hm_chr") != (pos == "hm_pos"):
        raise ValueError("Use coordinate columns from the same assembly.")
    check_table_build(metadata, build, harmonized=pos == "hm_pos")


@dataclass(frozen=True)
class Columns:
    header: tuple[str, ...]
    names: dict[str, str]
    indexes: dict[str, int]
    vcf: bool
    build: str
    build_columns: tuple[int, ...]

    @classmethod
    def parse(cls, header: tuple[str, ...], mapping: dict[str, str] | None, build: str) -> Columns:
        if not all(name.strip() for name in header) or len(set(header)) != len(header):
            raise ValueError("Supply a site table with unique nonempty column names.")
        vcf = header[:len(_VCF)] == _VCF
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
        keys = {"hmpos_build"} if names["pos"].strip().lower() == "hm_pos" else {"genome_build", "assembly"}
        build_columns = tuple(i for i, field in enumerate(header) if field.strip().lower() in keys)
        return cls(header, names, {field: header.index(name) for field, name in names.items()}, vcf, build, build_columns)

    def site(self, fields: list[str], line: int) -> Site:
        if len(fields) != len(self.header):
            raise ValueError(f"Unexpected column count on site table line {line}.")
        for i in self.build_columns:
            if fields[i] not in _MISSING:
                check_table_build(["#genome_build=" + fields[i]], self.build)
        index = self.indexes
        chrom, pos = fields[index["chrom"]], fields[index["pos"]]
        if not self.vcf and (
            chrom in _MISSING or pos in _MISSING or ("end" in index and fields[index["end"]] in _MISSING)
        ):
            return Site(fields, chrom, 0, 0, None)
        if not chrom or chrom == "." or not chrom.isprintable() or " " in chrom:
            raise ValueError(f"Invalid site contig on line {line}.")
        start = _position(pos, line)
        alleles = (fields[index["ref"]], fields[index["alt"]]) if "ref" in index else None
        ref, alt = alleles or ("", "")
        end = start + max(1, len(ref)) - 1
        if self.vcf:
            if not ref or ref == "." or not alt:
                raise ValueError(f"Missing VCF allele field on line {line}.")
            end = reference_end(start, ref, alt, fields[7])
        elif "end" in index:
            end = _position(fields[index["end"]], line)
        if end < start + max(1, len(ref)) - 1 or end > _MAX:
            raise ValueError(f"Invalid site span on line {line}.")
        return Site(fields, chrom, start, end, alleles)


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
        with open_genomic_binary(self.path, allow_archive=False) as stream:
            lines = enumerate(stream, 1)
            for _, raw in lines:
                self.digest.update(raw)
                text = raw.decode("utf-8").rstrip("\r\n")
                if not text:
                    continue
                fields = tuple(text.split("\t"))
                if text.startswith("#") and not text.startswith("#CHROM\t"):
                    names = self.mapping or {"chrom": "chrom", "pos": "pos"}
                    if text.startswith("##") or names.get("chrom") not in fields or names.get("pos") not in fields:
                        metadata.append(text)
                        continue
                self.columns = Columns.parse(fields, self.mapping, self.build)
                if not self.columns.vcf and any(s.startswith("##fileformat=VCF") for s in metadata):
                    raise ValueError("Missing sites-only VCF header.")
                check_site_build(metadata, self.build, self.columns.names)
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
