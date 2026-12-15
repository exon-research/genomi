"""Synthetic public releases and per-run evidence for ClinVar storage tests."""

from __future__ import annotations

import gzip
from pathlib import Path

from genomi.evidence import build_clinvar_gene_index, build_clinvar_rsid_index, import_clinvar_vcf
from genomi.evidence.store.clinvar_binding import ALIAS
from genomi.evidence.store.connection import connect_evidence
from genomi.runtime.libraries import manager
from genomi.runtime.paths import genomi_data_root
from genomi.runtime.sqlite_support import connect_readonly_sqlite
from tests.support.capabilities.external_layers import EvidenceImportTestBase, _insert_genotype_support


class ClinVarStorageCase(EvidenceImportTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.home = genomi_data_root()
        self.first = self.home / "run #1 ?" / "evidence.sqlite"
        self.second = self.home / "另一个样本" / "evidence.sqlite"

    def install(self, build="GRCh38", release="2026-01-01", *, count=260, start=100) -> Path:
        path = Path(manager.status(f"clinvar-{build.lower()}")["required_paths"][0])
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write(
                f"##fileformat=VCFv4.2\n##fileDate={release}\n##reference={build}\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            )
            for pos in range(start, start + count):
                alt = "G,T" if pos == start else "G"
                handle.write(
                    f"1\t{pos}\t{pos}\tA\t{alt}\t.\t.\tALLELEID={pos};CLNSIG=Pathogenic;"
                    f"GENEINFO=ONE:1|TWO:2;RS={pos}|rs{pos}0;FLAG;EXTRA=Ω{pos}\n"
                )
        return path

    def local_import(self, path: Path, source: Path, *, gt: str = "0/1", limit: int | None = None) -> None:
        _insert_genotype_support(path, "1", 100, "A", "G", genotype=gt)
        import_clinvar_vcf(source, path, max_records=limit)
        build_clinvar_gene_index(path)
        build_clinvar_rsid_index(path)

    def local_counts(self, path: Path) -> tuple[int, ...]:
        with connect_readonly_sqlite(path) as db:
            return tuple(db.execute(f"select count(*) from {name}").fetchone()[0] for name in (
                "clinvar_variants", "clinvar_variant_genes", "clinvar_variant_rsids",
            ))

    def attached(self, path: Path) -> Path:
        with connect_evidence(path) as db:
            return next(Path(row[2]) for row in db.execute("pragma database_list") if row[1] == ALIAS)
