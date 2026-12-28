"""Translate file-local phase into one VCF without joining unrelated calls."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .agi_phase import PhaseSources
from .indexed_vcf import format_declarations
from .phase_sets import Copy, Phase, phase_links
from .sample_fields import parse_sample
from .vcf import VcfHeader


@dataclass
class ExportPhase:
    sources: PhaseSources
    scalar_only: bool
    ids: dict[Copy | Phase, int] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def for_index(cls, db: sqlite3.Connection, *, scalar_only: bool) -> ExportPhase | None:
        # The offset index also covers old supplements with no retained phase
        # ranges. Single-file and structural-only additions need no changes.
        if db.execute("select 1 from records where offset < 0 limit 1").fetchone() is None:
            return None
        return cls(PhaseSources.read(db), scalar_only)

    def header(self, header: VcfHeader) -> VcfHeader:
        # A combined index has one sample and just the primary VCF header.
        if len(header.samples) != 1:
            raise ValueError("single_sample_required")
        meta = [line for line in header.meta if not {"PS", "PSL"}.intersection(format_declarations((line,)))]
        meta.append('##FORMAT=<ID=PS,Number=1,Type=Integer,Description="Export-local phase set">')
        if not self.scalar_only:
            meta.append('##FORMAT=<ID=PSL,Number=.,Type=String,Description="Export-local phase set per copy">')
        return VcfHeader(meta, header.columns)

    def _identifier(self, key: Copy | Phase) -> str:
        # Canonical keys include the member, type and normalized token. Do
        # not write opaque labels or member identifiers into the merged VCF.
        identifier = self.ids.setdefault(key, len(self.ids) + 1)
        if identifier > 2**31 - 1:
            raise ValueError("too_many_phase_sets")
        return str(identifier)

    def call(self, offset: int, fmt: str, sample: str) -> tuple[str, str]:
        if "|" not in sample and "PS" not in fmt and not (self.scalar_only and sample.startswith("/")):
            return fmt, sample
        values = parse_sample(fmt, sample)
        gt = values.get("GT", "")
        member, text_ps = self.sources.at(offset)
        links = phase_links(gt, values, member=member, text_ps=text_ps)
        # PharmCAT reads an initial VCF 4.5 phase sign as an empty allele.
        # Interpret it before choosing the matcher's equivalent GT spelling.
        if self.scalar_only and gt.startswith(("/", "|")):
            values["GT"] = gt[1:]
        self._project(values, gt, links)
        if not values:
            return ".", "."
        return ":".join(values), ":".join(value or "." for value in values.values())

    def _project(self, values: dict[str, str], gt: str, links: Phase | None) -> None:
        block: Copy | Phase | None = None
        if links:
            first = next(copy for copy in links if copy is not None)
            if first[1] != "PSL":
                # The implicit set is distinct even from numeric zero.
                block = first
            elif not self.scalar_only:
                # Keep copy order, partial lists and bridges between lists.
                values.pop("PS", None)
                values["PSL"] = ",".join(self._identifier(copy) if copy else "." for copy in links)
                return
            elif len(links) == 2 and "/" not in gt:
                # PharmCAT ignores PSL. Only group identical ordered diploid
                # vectors, without inferring links or permuting GT slots.
                block = links

        for key in ("PSL", "PSO", "PSQ"):
            values.pop(key, None)
        if block is not None:
            values["PS"] = self._identifier(block)
            return

        # Unsupported annotations and unknown members must never fall back
        # to a file-wide implicit set. Keep the allele order and ploidy.
        values.pop("PS", None)
        values.pop("PQ", None)
        if "|" in gt:
            if gt.startswith(("/", "|")):
                gt = gt[1:]
            values["GT"] = gt.replace("|", "/")
