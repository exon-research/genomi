"""Cross-build archive matches require an unambiguous aligned sample allele."""

import gzip
import json

from genomi.active_genome_index.active_genome_index import ActiveGenomeIndexNeed, create_active_genome_index, open_reader
from genomi.clinvar_match_model import ClinVarLifters, lift_probe
from genomi.evidence import import_clinvar_vcf, match_clinvar_variants, match_clinvar_variants_from_active_genome_index
from genomi.runtime.liftover import chain_file_path, get_liftover
from genomi.tables import GenomeTables
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

# Ends on both sides of position 101 agree, but that base is unaligned.
# Bases 151-155 have competing placements. Bases 201-300 map in reverse.
FORWARD = """chain 10 chr1 1000 + 0 200 chr1 1000 + 0 200 1
100 1 1
99

chain 5 chr1 1000 + 150 155 chr2 1000 + 100 105 2
5

chain 10 chr1 1000 + 200 300 chr1 1000 - 400 500 3
100

"""
REVERSE = """chain 10 chr1 1000 + 0 200 chr1 1000 + 0 200 1
100 1 1
99

chain 5 chr2 1000 + 100 105 chr1 1000 + 150 155 2
5

chain 10 chr1 1000 + 500 600 chr1 1000 - 700 800 3
100

"""
HEADER = "##fileformat=VCFv4.2\n##reference=GRCh37\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
SAMPLE = """FORMAT SAMPLE
1 10 . CG C . PASS . GT:AD 0/1:10,12
1 99 . ACTG A . PASS . GT:AD 0/1:9,6
1 100 . C CA . PASS . GT:AD 0/1:10,12
1 151 . G T . PASS . GT:AD 0/1:9,12
1 201 . A C . PASS . GT:AD 1/1:0,14
1 210 . AC TT,GA . PASS . GT:AD 0/2:12,0,11
1 220 . G GC . PASS . GT:AD 1/1:0,14
"""
LIBRARY = """1 10 1 CG C . . RS=1
1 99 2 ACTG A . . RS=2
1 100 3 C CA . . RS=3
1 151 4 G T . . RS=4
1 581 5 G GC . . RS=5
1 590 6 GT TC . . RS=6
1 590 7 GT AA . . RS=7
1 591 8 AC GA . . RS=8
1 600 9 T G . . RS=9
1 600 10 A C . . RS=10
"""


class CrossBuildSpanTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def install_chains(self, forward, reverse):
        for src, dst, chain in (("GRCh37", "GRCh38", forward), ("GRCh38", "GRCh37", reverse)):
            path = chain_file_path(src, dst)
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt") as out:
                out.write(chain)
        get_liftover.cache_clear()
        self.mapper = ClinVarLifters(get_liftover("GRCh37", "GRCh38"), get_liftover("GRCh38", "GRCh37"))

    def setUp(self):
        super().setUp()
        self.addCleanup(get_liftover.cache_clear)
        self.install_chains(FORWARD, REVERSE)
        self.library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.library.parent.mkdir(parents=True)
        with gzip.open(self.library, "wt") as out:
            out.write(HEADER.replace("GRCh37", "GRCh38") + "\n" + LIBRARY.replace(" ", "\t"))
        self.vcf = self.genomi_home / "source.vcf"
        self.vcf.write_text(HEADER + "\t" + SAMPLE.replace(" ", "\t"))

    def test_all_bases_must_be_unique_and_contiguous(self):
        lift = self.mapper.forward.lift_span
        self.assertEqual(lift("1", 100, 1), ("1", 100, "+"))
        self.assertEqual(lift("1", 102, 1), ("1", 102, "+"))
        for pos, length in ((0, 1), (1, 0), (100, 3), (150, 7), (200, 2), (301, 1)):
            with self.subTest(pos=pos, length=length):
                self.assertIsNone(lift("1", pos, length))
        self.assertEqual(lift("chr1", 210, 2), ("chr1", 590, "-"))
        self.assertEqual(self.mapper.reverse.lift_span("chr1", 590, 2), ("chr1", 210, "-"))

    def test_return_span_must_restore_chromosome_position_and_orientation(self):
        for target in ("chr2 1000 + 19 20", "chr1 1000 + 20 21", "chr1 1000 - 980 981"):
            with self.subTest(target=target):
                self.install_chains(FORWARD, f"chain 10 chr1 1000 + 19 20 {target} 1\n1\n\n")
                self.assertIsNotNone(self.mapper.reverse.lift_span("1", 20, 1))
                self.assertIsNone(lift_probe(self.mapper, "1", 20, "T", "A"))

    def test_reverse_ambiguity_drops_both_sample_loci_and_overlapping_spans(self):
        # Source positions 21 and 351 both map to target 21. Target 588
        # lies inside a reversed substitution with unique endpoints.
        self.install_chains(
            FORWARD
            + "chain 5 chr1 1000 + 350 400 chr1 1000 + 20 70 4\n50\n\n"
            + "chain 5 chr2 1000 + 0 1 chr1 1000 + 587 588 5\n1\n\n",
            REVERSE
            + "chain 5 chr1 1000 + 20 70 chr1 1000 + 350 400 4\n50\n\n"
            + "chain 5 chr1 1000 + 587 588 chr2 1000 + 0 1 5\n1\n\n",
        )
        for pos in (21, 351):
            self.assertEqual(self.mapper.forward.lift_span("1", pos, 1), ("1", 21, "+"))
            self.assertIsNone(lift_probe(self.mapper, "1", pos, None, "C", array=True))
        self.assertIsNone(lift_probe(self.mapper, "1", 20, "A", "AT"))
        self.assertIsNone(lift_probe(self.mapper, "1", 19, "CA", "C"))
        self.assertEqual(self.mapper.forward.lift_span("1", 212, 3), ("1", 587, "-"))
        self.assertIsNone(lift_probe(self.mapper, "1", 212, "ACT", "CGA"))

        self.vcf.write_text(
            HEADER + "\tFORMAT\tS\n"
            + "".join(f"1\t{pos}\t.\tA\tC\t.\tPASS\t.\tGT\t0/1\n" for pos in (21, 201, 351))
        )
        with gzip.open(self.library, "wt") as out:
            out.write(
                HEADER.replace("GRCh37", "GRCh38") + "\n"
                "1\t21\t1\tA\tC\t.\t.\tCLNSIG=Benign\n"
                "1\t600\t2\tT\tG\t.\t.\tCLNSIG=Benign\n"
            )
        db = self.genomi_home / "archive.sqlite"
        output = self.genomi_home / "direct.jsonl"
        import_clinvar_vcf(self.library, db, genome_build="GRCh38")
        result = match_clinvar_variants(self.vcf, db, output, genome_build="GRCh37", cache_genome_build="GRCh38")
        self.assertEqual(result["stats"]["lift_dropped_alleles"], 2)
        self.assertEqual(json.loads(output.read_text())["sample_variant"]["pos"], 201)
        self.tool("genomi.parse_source", source=str(self.vcf), genome_build="GRCh37")
        query = self.tool("clinvar.query_matches")
        self.assertEqual(query["evidence_envelope"]["coverage"]["lift_dropped_alleles"], 2)
        (row,) = query["match_records"]
        self.assertEqual((row["sample_call"]["pos"], row["liftover"]["strand"]), (201, "-"))
        (group,) = self.tool("clinvar.scan_candidates")["candidates_by_evidence_group"]
        (candidate,) = group["candidates"]
        self.assertEqual((candidate["variant"], candidate["clinvar_ids"]), ("1-201-A-C", ["2"]))

    def test_only_literal_supported_probes(self):
        self.assertEqual(lift_probe(self.mapper, "1", 10, None, "T", array=True), ("1", 10, "+", None, "T"))
        self.assertIsNone(lift_probe(self.mapper, "1", 210, None, "A", array=True))
        for ref, alt in (("G", "*"), ("G", "<DEL>"), ("N", "A"), ("T", "N"), (None, "T"), ("GA", "G")):
            with self.subTest(ref=ref, alt=alt):
                self.assertIsNone(lift_probe(self.mapper, "1", 210, ref, alt))

    def test_both_readers_preserve_native_observations_and_archive_keys(self):
        db = self.genomi_home / "archive.sqlite"
        output = self.genomi_home / "direct.jsonl"
        import_clinvar_vcf(self.library, db, genome_build="GRCh38")
        result = match_clinvar_variants(self.vcf, db, output, genome_build="GRCh37", cache_genome_build="GRCh38")
        self.assertEqual(result["stats"]["lift_dropped_alleles"], 4)
        direct = [json.loads(line) for line in output.read_text().splitlines()]
        self.tool("genomi.parse_source", source=str(self.vcf), genome_build="GRCh37")
        indexed = self.tool("clinvar.query_matches")["match_records"]
        for records, key in ((direct, "sample_variant"), (indexed, "sample_call")):
            self.assertEqual(len(records), 3)
            seen = set()
            for row in records:
                sample, target = row[key], row["clinvar"]
                trace = (row["match_provenance"] if key == "sample_variant" else row)["liftover"]
                self.assertEqual(trace["lifted_pos"], target["pos"])
                seen.add((
                    sample["pos"], sample["ref"], sample["alt"], trace["strand"],
                    target["pos"], target["ref"], target["alt"],
                ))
            self.assertEqual(seen, {
                (10, "CG", "C", "+", 10, "CG", "C"),
                (201, "A", "C", "-", 600, "T", "G"),
                (210, "AC", "GA", "-", 590, "GT", "TC"),
            })
        with GenomeTables(workspace=self.genomi_home) as genome:
            matches = genome.query_matches(variation_ids=["6"])
            (call,) = genome.match_calls(matches, fields=["AD"])
            self.assertEqual((call["pos"], call["alt"], call["record_alt"]), (210, "GA", "TT,GA"))
            self.assertEqual((call["gt"], call["format_AD"]), ("0/2", "12,0,11"))

    def test_chain_replacement_invalidates_both_readers_without_restart(self):
        db = self.genomi_home / "my.sqlite"
        output = self.genomi_home / "personal.jsonl"
        import_clinvar_vcf(self.library, db, genome_build="GRCh38")
        self.tool("genomi.parse_source", source=str(self.vcf), genome_build="GRCh37")

        def read_both():
            match_clinvar_variants(self.vcf, db, output, genome_build="GRCh37", cache_genome_build="GRCh38")
            indexed = self.tool("clinvar.query_matches")["match_records"]
            return len(output.read_text().splitlines()), len(indexed)

        self.assertEqual(read_both(), (3, 3))
        path = chain_file_path("GRCh37", "GRCh38")
        with gzip.open(path, "wt") as out:
            out.write("chain 10 chr1 1000 + 0 20 chr1 1000 + 0 20 1\n20\n\n")
        self.assertEqual(read_both(), (1, 1))
        self.assertEqual(self.mapper.forward.lift_span("1", 210, 2), ("1", 590, "-"))
        self.assertIsNone(get_liftover("GRCh37", "GRCh38").lift_span("1", 210, 2))

    def test_builds_follow_sample_and_release_in_both_readers(self):
        db = self.genomi_home / "release.sqlite"
        agi = self.genomi_home / "calls.agi"
        output = self.genomi_home / "matches.jsonl"
        import_clinvar_vcf(self.library, db, genome_build="hg38")
        create_active_genome_index(self.vcf, agi)
        reader = open_reader(agi, need=ActiveGenomeIndexNeed.VARIANT, genome_build="hg19")
        for method, source in (
            (match_clinvar_variants, self.vcf),
            (match_clinvar_variants_from_active_genome_index, reader),
        ):
            with self.subTest(method=method.__name__):
                for params in ({}, {"genome_build": "hg19", "cache_genome_build": "38"}):
                    method(source, db, output, **params)
                    rows = [json.loads(line) for line in output.read_text().splitlines()]
                    self.assertEqual(sorted(int(row["clinvar"]["clinvar_id"]) for row in rows), [1, 6, 9])
                with self.assertRaisesRegex(ValueError, "Conflicting sample"):
                    method(source, db, output, genome_build="38")
                with self.assertRaisesRegex(ValueError, "imported release"):
                    method(source, db, output, cache_genome_build="GRCh37")
        import_clinvar_vcf(self.library, db, force=True, max_records=1)
        for method, source in (
            (match_clinvar_variants, self.vcf),
            (match_clinvar_variants_from_active_genome_index, reader),
        ):
            with self.assertRaisesRegex(ValueError, "complete ClinVar release"):
                method(source, db, output)
