"""Trace optional sample-side VCF padding removal without replacing exact evidence."""

import gzip
import json
from itertools import product
from pathlib import Path
from unittest import mock

from genomi.coordinates import trim_allele
from genomi.runtime.libraries import manager
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

QUERY = "clinvar.query_matches"


class ClinVarTrimmingTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def prepare(self, samples, release, build="GRCh38"):
        path = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        header = "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        cols = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO"
        with gzip.open(path, "wt") as stream:
            stream.write(
                header + "##source=ClinVar\n##fileDate=20260301\n" + cols + "\n"
            )
            for pos, ref, alt, number in release:
                stream.write(
                    f"1\t{pos}\t{number}\t{ref}\t{alt}\t.\t.\tCLNSIG=Benign;GENEINFO=SIM:10\n"
                )
        vcf = self.genomi_home / "padded.vcf"
        with vcf.open("w") as stream:
            stream.write(header.replace("GRCh38", build) + cols + "\tFORMAT\tSAMPLE\n")
            for pos, ref, alts, gt, ft in samples:
                stream.write(
                    f"chr1\t{pos}\t.\t{ref}\t{alts}\t60\tPASS\t.\tGT:FT\t{gt}:{ft}\n"
                )
        self.tool("genomi.parse_source", source=str(vcf), genome_build=build)

    def test_high_alt_index_is_resolvable_in_export_and_interactive_evidence(self):
        alts = ["".join(a) for a in product("ACGT", repeat=4)]
        self.prepare([(100, "C", ",".join(alts), "0|256", "PASS")], [(100, "C", alts[-1], 601)])
        path = self.genomi_home / "observations.jsonl"
        (record,) = self.tool(QUERY, output=str(path))["match_records"]
        self.assertEqual(record["sample_call"]["genotype_alts"], alts)
        self.assertEqual(record["sample_call"]["genotype"], "0|256")
        self.assertEqual(record, json.loads(path.read_bytes()))

    def test_called_alt_only_and_exact_sibling_are_separate(self):
        self.prepare(
            [(201, "ACGT", "ATGT,A,AGGT", "1|2", "PASS")],
            [(201, "ACGT", "A", 11), (202, "C", "T", 12), (202, "C", "G", 13)],
        )
        before = self.tool(QUERY)
        self.assertEqual(before["page"]["total"], 1)
        answer = self.tool(QUERY, include_trimmed_sample_alleles=True)
        self.assertEqual(answer["page"]["total"], 2)
        hits = {r["clinvar"]["clinvar_id"]: r for r in answer["match_records"]}
        self.assertEqual(hits.keys(), {"11", "12"})
        native, shortened = hits["11"], hits["12"]
        self.assertEqual(native["match_basis"], "multiallelic_alt")
        self.assertEqual(shortened["match_basis"], "trimmed_sample_allele")
        self.assertEqual(
            shortened["sample_padding"], {"left_bases": 1, "right_bases": 2}
        )
        call = shortened["sample_call"]
        self.assertEqual(call["record_offset"], native["sample_call"]["record_offset"])
        self.assertEqual(
            (call["pos"], call["ref"], call["alt"], call["genotype"]),
            (201, "ACGT", "ATGT", "1|2"),
        )
        self.assertEqual(call["genotype_alts"], ["ATGT", "A", "AGGT"])
        self.assertIsNone(shortened.get("locus_issue"))
        self.assertEqual(shortened["clinvar"]["pos"], 202)
        self.assertEqual(
            answer["evidence_envelope"]["coverage"]["trimmed_sample_matches"], 1
        )
        self.assertEqual(self.tool(QUERY)["match_records"], before["match_records"])
        scan = self.tool("clinvar.scan_candidates")
        self.assertEqual(scan["summary"]["selected_candidate_variants"], 1)
        snapshot = self.tool("evidence_updates.record_finding_snapshot")
        self.assertEqual(snapshot["finding_snapshot"]["finding_count"], 1)
        exported = Path(self.genomi_home) / "exact.jsonl"
        self.tool("clinvar.match_variants", output=str(exported))
        self.assertEqual(
            json.loads(exported.read_text())["clinvar"]["clinvar_id"], "11"
        )

    def test_filtered_positions_partial_calls_and_other_alleles_are_not_recovered(self):
        self.prepare(
            [
                (101, "TTG", "TG", "0/1", "PASS"),
                (150, "AC", "AT", "0/1", "LowDP"),
                (180, "AAC", "AAG", "./1", "PASS"),
                (200, "AAC", "AAG", "0/1", "PASS"),
            ],
            [
                (101, "TT", "T", 11),
                (102, "TT", "T", 12),
                (151, "C", "T", 13),
                (182, "C", "G", 14),
                (202, "C", "G", 15),
                (202, "G", "C", 16),
            ],
        )
        rows = self.tool(QUERY, include_trimmed_sample_alleles=True, genes=["sim"])[
            "match_records"
        ]
        self.assertCountEqual([r["clinvar"]["clinvar_id"] for r in rows], ["11", "15"])
        self.assertTrue(all(r["match_basis"] == "trimmed_sample_allele" for r in rows))

    def test_paging_binds_the_requested_comparison(self):
        self.prepare(
            [(100, "CA", "CT", "0/1", "PASS")],
            [(101, "A", "T", n) for n in range(1, 28)],
        )
        hit = self.tool(QUERY, include_trimmed_sample_alleles=True)
        self.assertEqual(hit["page"]["remaining"], 2)
        (action,) = hit["evidence_envelope"]["next_actions"]
        params = action["params"]
        self.assertTrue(params["include_trimmed_sample_alleles"])
        self.assertEqual(self.tool(QUERY, **params)["page"]["emitted"], 2)
        invalid = self.tool(
            QUERY, error=True, **{**params, "include_trimmed_sample_alleles": False}
        )
        self.assertEqual(invalid["error"], "invalid_params")
        self.assertEqual(self.tool(QUERY)["coverage_state"], "in_scope_empty")

    def test_conflicts_are_checked_at_the_original_sample_anchor(self):
        self.prepare(
            [(300, "GAC", "GTC", gt, "PASS") for gt in ("1/1", "0/0")],
            [(301, "A", "T", 12)],
        )
        (match,) = self.tool(QUERY, include_trimmed_sample_alleles=True)[
            "match_records"
        ]
        self.assertEqual(match["locus_issue"], "conflicting_genotypes")
        observations = self.tool("active_genome_index.query_records", regions=["1:300"])
        records = observations["regions"][0]["records"]
        self.assertEqual(len(records), 2)
        self.assertEqual(
            match["sample_call"]["record_offset"], records[0]["record_offset"]
        )

    def test_shifted_substitution_keeps_passing_conflicts_at_both_anchors(self):
        samples = []
        release = []
        for pos, alt, gt, ft in (
            (100, "A", "1/1", "PASS"),
            (200, "G", "0/0", "PASS"),
            (300, "G", "0/1", "PASS"),
            (400, "A", "1/1", "LowDP"),
            (500, "G", "0/0", "LowDP"),
        ):
            samples.append((pos, "ATC", "AGC", "1/1", "PASS"))
            samples.append((pos + 1, "T", alt, gt, ft))
            release.append((pos + 1, "T", "G", pos))
        self.prepare(samples, release)
        result = self.tool(QUERY, include_trimmed_sample_alleles=True)
        rows = {
            row["sample_call"]["pos"]: row.get("locus_issue")
            for row in result["match_records"]
            if row["match_basis"] == "trimmed_sample_allele"
        }
        self.assertEqual(
            rows,
            {
                100: "conflicting_genotypes",
                200: "conflicting_genotypes",
                300: "conflicting_genotypes",
                400: None,
                500: None,
            },
        )

    def test_two_equivalent_padded_calls_stay_distinct_without_claiming_a_conflict(self):
        self.prepare(
            [(100, "GCA", "ACA", "1/1", "PASS"), (100, "GC", "AC", "1/1", "PASS")],
            [(100, "G", "A", 12)],
        )
        rows = self.tool(QUERY, include_trimmed_sample_alleles=True)["match_records"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["sample_call"]["ref"] for row in rows}, {"GCA", "GC"})
        self.assertEqual({row["sample_padding"]["right_bases"] for row in rows}, {1, 2})
        self.assertTrue(all(row.get("locus_issue") is None for row in rows))

    def test_inner_conflicts_survive_sample_trimming_on_either_side(self):
        self.prepare(
            [
                (140, "GTC", "AAC", "0/1", "PASS"),
                (140, "GTCC", "AACC", "0/1", "PASS"),
                (141, "T", "A", "0/0", "PASS"),
                (240, "GTC", "GAG", "0/1", "PASS"),
                (242, "C", "G", "0/0", "PASS"),
            ],
            [(140, "GT", "AA", 11), (241, "TC", "AG", 12)],
        )
        rows = self.tool(QUERY, include_trimmed_sample_alleles=True)["match_records"]
        self.assertEqual(len(rows), 3)
        self.assertEqual({r.get("locus_issue") for r in rows}, {"conflicting_genotypes"})

    def test_liftover_cannot_silently_drop_the_requested_comparison(self):
        self.prepare(
            [(201, "CG", "CA", "0/1", "PASS")], [(202, "G", "A", 12)], build="GRCh37"
        )
        # Allow the cross-build release to be discovered. No chain is actually
        # needed because the option must stop before lifting any records.
        status = manager.status

        def available(name, *args, **kwargs):
            if name == "liftover-chains":
                return {"installed": True}
            return status(name, *args, **kwargs)

        with mock.patch.object(manager, "status", side_effect=available):
            answer = self.tool(QUERY, include_trimmed_sample_alleles=True)
        self.assertEqual(answer["status"], "source_unavailable")
        self.assertEqual(answer["reason"], "same_build_required_for_sample_trimming")
        self.assertEqual(answer["library"], "clinvar-grch37")
        envelope = answer["evidence_envelope"]
        self.assertEqual(envelope["operation"], QUERY)
        self.assertEqual(envelope["finding_state"], "not_assessed")
        self.assertFalse(envelope["negative_inference"]["allowed"])

    def test_every_short_edit_reconstructs_the_original_alternate(self):
        words = ["".join(x) for n in (1, 2, 3) for x in product("ACGT", repeat=n)]
        for ref, alt in product(words, repeat=2):
            probe = trim_allele(7, ref, alt)
            removable = (
                ref != alt
                and min(len(ref), len(alt)) > 1
                and (ref[0] == alt[0] or ref[-1] == alt[-1])
            )
            self.assertEqual(probe is not None, removable, (ref, alt))
            if probe:
                pos, r, a = probe
                left = pos - 7
                self.assertTrue(r and a)
                self.assertEqual(ref[left : left + len(r)], r)
                self.assertEqual(ref[:left] + a + ref[left + len(r) :], alt)
                self.assertIsNone(trim_allele(pos, r, a))

    def test_only_unambiguous_changed_literal_sequences_can_be_shortened(self):
        for r, a in [
            ("A", "T"),
            ("TA", "T"),
            ("AC", "AC"),
            ("AN", "AT"),
            ("AC", "<CA>"),
            ("TA", "T[chr2:4["),
            ("TT", "*"),
            ("GGA", "GTA,GCA"),
            ("AC", "GT"),
        ]:
            with self.subTest(ref=r, alt=a):
                self.assertIsNone(trim_allele(45, r, a))
        self.assertEqual(trim_allele(45, "TCACA", "TGACA"), (46, "C", "G"))
        self.assertEqual(trim_allele(45, "AAA", "AA"), (45, "AA", "A"))
