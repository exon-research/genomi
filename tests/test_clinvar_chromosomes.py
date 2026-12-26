"""Exact matching uses every supported alias without combining nearby or unrelated contigs."""

import gzip
from collections import Counter

from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


class ClinVarContigTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def matches(self, samples, references):
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        library.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(library, "wt") as stream:
            stream.write("##fileformat=VCFv4.2\n##fileDate=20260820\n##source=ClinVar\n##reference=GRCh38\n")
            stream.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for number, (chrom, pos) in enumerate(references, 1):
                stream.write(f"{chrom}\t{pos}\t{number}\tC\tT\t.\t.\tALLELEID={number};CLNSIG=Benign\n")
        sample = self.genomi_home / "contigs.vcf"
        with sample.open("w") as stream:
            stream.write("##fileformat=VCFv4.2\n##reference=GRCh38\n")
            stream.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tPERSON\n")
            for chrom, pos in samples:
                stream.write(f"{chrom}\t{pos}\t.\tC\tT\t40\tPASS\t.\tGT:DP\t1:45\n")
        self.tool("genomi.parse_source", source=str(sample), genome_build="GRCh38")
        result = self.tool("clinvar.query_matches")
        self.assertEqual(result["page"]["remaining"], 0)
        return result["match_records"]

    def test_chr_m_meets_bare_mt_without_changing_coordinates(self):
        records = self.matches([("chrM", 210), ("chr1", 900)], [("MT", 211), ("MT", 210), ("1", 900)])
        observed = [(r["sample_call"]["chrom"], r["clinvar"]["chrom"], r["clinvar"]["pos"]) for r in records]
        self.assertCountEqual(observed, [("chrM", "MT", 210), ("chr1", "1", 900)])

    def test_all_mitochondrial_spellings_preserve_distinct_source_evidence(self):
        names = ["MT", "M", "chrM", "chrMT"]
        samples = [(name, i + 210) for i, name in enumerate(names)]
        references = [(name, pos) for name in names for _, pos in samples]
        records = self.matches(samples, references + [("chrM_random", 210), ("Y", 210)])
        seen = Counter((r["sample_call"]["chrom"], r["clinvar"]["chrom"]) for r in records)
        self.assertEqual(seen, Counter((a, b) for a in names for b in names))
        self.assertEqual(len({r["clinvar"]["clinvar_id"] for r in records}), 16)
        self.assertTrue(all(r["sample_call"]["pos"] == r["clinvar"]["pos"] for r in records))

    def test_mixed_autosomes_do_not_double_count_matches(self):
        records = self.matches([("chr1", 200), ("2", 201)], [("1", 200), ("chr1", 200), ("chr2", 201), ("12", 201)])
        self.assertCountEqual([r["clinvar"]["clinvar_id"] for r in records], ["1", "2", "3"])

    def test_aliases_group_by_allele_without_losing_source_identifiers(self):
        rows = self.matches(
            [("chrM", 230), ("1", 230), ("chrM_random", 230), ("chrM", 231)],
            [("MT", 230), ("M", 230), ("1", 230), ("chr1", 230), ("chrM_random", 230), ("MT", 231)],
        )
        self.assertEqual(len(rows), 6)
        scan = self.tool("clinvar.scan_candidates")
        self.assertEqual(scan["summary"]["selected_candidate_variants"], 4)
        snapshot = self.tool("evidence_updates.record_finding_snapshot")
        self.assertEqual(snapshot["finding_snapshot"]["finding_count"], 6)

    def test_repeated_calls_with_different_aliases_are_one_finding(self):
        rows = self.matches([("M", 230), ("chrMT", 230)], [("MT", 230)])
        self.assertEqual(len({r["sample_call"]["record_offset"] for r in rows}), 2)
        snapshot = self.tool("evidence_updates.record_finding_snapshot")
        self.assertEqual(snapshot["finding_snapshot"]["finding_count"], 1)
        compared = self.tool("evidence_updates.compare_finding_snapshot")
        self.assertEqual(compared["comparison_state"], "library_unchanged_since_snapshot")
