"""End-to-end coverage of synthetic ClinVar alleles spanning multiple gVCF records."""

import gzip
from pathlib import Path

from genomi.operations import call_operation
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.runtime.paths import genomi_data_root
from tests.test_clinvar_span import FORWARD, REVERSE
from tests.test_rare_variant_assessment import SCREEN, TRIAGE, _gene, _vcf
from tests.test_rare_variants import SINGLE, VCF_HEADER, RareVariantTestCase, _clinvar_row

# One closed interval [100, 4196], crossing several AGI span bins.
LONG_REF = "A" + "C" * 4096


def block(start: int, end: int, minimum: int = 25) -> str:
    return f"17 {start} . C <NON_REF> . PASS END={end} GT:DP:GQ:MIN_DP 0/0:30:99:{minimum}"


class SecondaryFindingSpanTests(RareVariantTestCase):
    def _targets(self, *alleles: tuple[int, str, str]) -> None:
        path = genomi_data_root() / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            handle.write("##fileformat=VCFv4.2\n##fileDate=2026-01-01\n##source=ClinVar\n")
            handle.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for i, (pos, ref, alt) in enumerate(alleles, 1):
                consequence = "SO:0001589|frameshift_variant" if len(ref) > 1 else "SO:0001583|missense_variant"
                handle.write(_clinvar_row("17", pos, i, ref, alt, "Pathogenic", SINGLE, "BRCA1", consequence) + "\n")

    def _screen(self, name: str, *rows: str) -> tuple[dict, dict]:
        self._parse(name + ".g.vcf", VCF_HEADER + "".join(row.replace(" ", "\t") + "\n" for row in rows))
        result = call_operation("rare_variants.screen_secondary_findings", {})
        self.assertEqual(result["status"], "completed", result)
        gene = next(row for row in result["genes"] if row["gene"] == "BRCA1")
        coverage = result["evidence_envelope"]["coverage"]
        for key in ("listed_clinvar_variant_count", "assessed_variant_count", "not_assessed_variant_count"):
            self.assertEqual(coverage[key], gene[key])
        self.assertEqual(coverage["not_assessed_reasons"], gene.get("not_assessed_reasons", {}))
        return gene, result

    def test_long_deletion_requires_continuous_closed_span_independent_of_snv_at_same_anchor(self) -> None:
        self._targets((100, "A", "T"), (100, LONG_REF, "A"))
        gene, _ = self._screen("adjacent", block(90, 500), block(501, 4196))
        self.assertEqual(gene["assessed_variant_count"], 2)
        self.assertEqual(gene["screen_state"], "none_observed_all_listed_variants_assessed")
        for name, second in (("inside", block(502, 4196)), ("last", block(501, 4195))):
            with self.subTest(name=name):
                gene, _ = self._screen(name, block(90, 500), second)
                self.assertEqual(gene["assessed_variant_count"], 1)
                self.assertEqual(gene["not_assessed_reasons"], {"incomplete_reference_interval": 1})

    def test_exact_deletion_is_positive_without_reference_calls_in_its_deleted_bases(self) -> None:
        self._targets((100, LONG_REF, "A"))
        gene, result = self._screen("positive", f"17 100 . {LONG_REF} A . PASS . GT:DP:GQ 0/1:30:99")
        self.assertEqual(gene["assessed_variant_count"], 1)
        finding, = result["findings"]
        self.assertEqual(finding["genotype"]["zygosity"], "heterozygous")
        self.assertEqual(finding["screen_copy_fit"], "copy_requirement_met")

    def test_interior_evidence_limits_an_otherwise_complete_interval(self) -> None:
        self._targets((100, LONG_REF, "A"))
        for reason, interior in (
            ("limited_reference_block_depth", block(501, 599, 9)),
            ("low_block_minimum_depth", block(501, 599, 7)),
            ("no_call_at_position", "17 501 . C . . FAIL END=599 GT:DP:GQ ./.:7:0"),
        ):
            with self.subTest(reason=reason):
                gene, result = self._screen(reason, block(90, 500), interior, block(600, 4200))
                self.assertEqual(gene["assessed_variant_count"], 0)
                self.assertEqual(gene["not_assessed_reasons"], {reason: 1})
                self.assertFalse(result["evidence_envelope"]["negative_inference"]["allowed"])

    def test_partial_minimum_depth_evidence_cannot_hide_an_uncovered_gap(self) -> None:
        self._targets((100, LONG_REF, "A"))
        gene, _ = self._screen("partial", block(90, 500, 8), block(502, 4200))
        self.assertEqual(gene["not_assessed_reasons"], {"incomplete_reference_interval": 1})

    def test_interior_variant_overrides_covering_reference_block(self) -> None:
        self._targets((100, LONG_REF, "A"))
        gene, _ = self._screen("masked", block(90, 4200), "17 501 . CC C . PASS . GT:DP:GQ 0/1:30:99")
        self.assertEqual(gene["not_assessed_reasons"], {"overlapping_variant": 1})

    def test_spanning_deletion_masks_interior_even_when_reference_record_overlaps_it(self) -> None:
        self._targets((101, "C", "T"))
        for name, rows in (("deletion", []), ("overlap", [block(101, 109)])):
            with self.subTest(name=name):
                gene, result = self._screen(name, "17 100 . AC A . PASS . GT:DP:GQ 0/1:30:99", *rows)
                self.assertEqual(gene["screen_state"], "not_assessed")
                self.assertEqual(gene["not_assessed_reasons"], {"overlapping_variant": 1})
                self.assertEqual(result["findings"], [])

    def test_screen_and_triage_use_the_reciprocal_sample_allele(self):
        self.addCleanup(get_liftover.cache_clear)
        for source, target, chain in (("37", "38", FORWARD), ("38", "37", REVERSE)):
            path = chain_file_path(source, target)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(chain.encode()))
        self._install_clinvar([
            _clinvar_row("1", pos, pos, ref, alt, "Pathogenic", SINGLE, "BRCA1", "SO:0001583|missense_variant")
            for pos, ref, alt in (
                (10, "CG", "C"), (99, "ACTG", "A"), (100, "C", "CA"), (151, "G", "T"),
                (551, "G", "A"), (590, "GT", "TC"), (600, "T", "G"),
            )
        ])
        sample = Path("mapped.g.vcf")
        sample.write_text(_vcf(
            "1 10 . CG C . PASS . GT:DP:GQ 0/1:30:80",
            "1 90 . A <NON_REF> . PASS END=160 GT:DP:GQ:MIN_DP 0/0:30:80:30",
            "1 201 . A C . PASS . GT:DP:GQ 1/1:30:80",
            "1 210 . AC TT,GA . PASS . GT:DP:GQ 0/2:30:80",
            "1 250 . C T . PASS . GT:DP:GQ 0/0:30:80",
        ))
        call_operation("genomi.parse_source", {"source": str(sample), "genome_build": "GRCh37"})
        triage = call_operation(TRIAGE, {})
        screen = call_operation(SCREEN, {})
        copies = {"1-10-CG-C": 1, "1-201-A-C": 2, "1-210-AC-GA": 1}
        self.assertEqual({row["row_id"]: row["genotype"]["alt_allele_count"] for row in triage["candidates"]}, copies)
        findings = {row["row_id"]: row["genotype"]["alt_allele_count"] for row in screen["findings"]}
        self.assertEqual(findings, {f"BRCA1:{allele}": count for allele, count in copies.items()})
        gene = _gene(screen, "BRCA1")
        self.assertCountEqual(gene["observed_variant_row_ids"], findings.keys())
        self.assertEqual(gene["assessed_variant_count"], 4)
        self.assertEqual(gene["not_assessed_reasons"], {"position_not_convertible_to_genome_build": 3})
