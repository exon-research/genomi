"""Order, quality and provenance for synthetic, multi-allele genotype reviews."""

from contextlib import closing
import json
import sqlite3
from pathlib import Path

import pytest

from genomi.evidence import init_evidence_db, query_genotype_support
from genomi.evidence.observations import measured_envelope
from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf

OP = "active_genome_index.classify_genotype_support"


def allele(pos, alt="G", ref="A", chrom="1"):
    return dict(chrom=chrom, pos=pos, ref=ref, alt=alt)


def genome(path):
    return vcf(
        path,
        "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60",
        "1 42 . A G,T . PASS . GT:DP:GQ 2/1:45:75",
        "1 51 . A G . PASS . GT:DP:GQ 0/1:3:50",
        "1 64 . A G . PASS . GT:DP:GQ 1/1:30:7",
        "1 71 . A G . PASS . GT:DP:GQ ./.:0:.",
        "1 83 . A AT . PASS . GT:DP:GQ 0/1:30:60",
        "1 91 . A G . PASS . GT:DP:GQ 0/0:30:60",
        *(f"1 101 rs{i} A G . PASS . GT:DP:GQ 0/1:30:60" for i in range(11)),
        "1 101 rs12 A G . PASS . GT:DP:GQ 1/1:30:60",
        *(f"1 115 rs{i+101} A G . PASS . GT:DP:GQ 0/1:30:60" for i in range(24)),
        "1 115 rs125 A G . PASS . GT:DP:GQ 1/1:30:60",
    )["path"]


class PanelObservationTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        src = genome(self.genomi_home / "synthetic.vcf")
        self.tool("genomi.parse_source", source=src, genome_build="GRCh38", auto_reference_fasta=False)

    def test_per_allele_evidence_matches_individual_invocations(self):
        targets = [
            allele(42, "T"), allele(23, chrom="chr1"), allele(42), allele(51), allele(64),
            allele(71), allele(83, "AT"), allele(91), allele(95), allele(42, "T"),
        ]
        panel = self.tool(OP, alleles=targets)
        self.assertEqual([row["variant"] for row in panel["results"]], targets)
        for row, target in zip(panel["results"], targets, strict=True):
            separate = self.tool(OP, **target)
            for key in ("agi_snapshot_id", "genome_build", "quality_thresholds", "defaults_applied"):
                self.assertEqual(panel[key], separate[key])
            for key in (
                "variant", "support_status", "sample_observation", "site_observation", "matched_records",
                "evidence_class", "accepted_report_evidence_classes", "evidence_boundaries",
            ):
                self.assertEqual(row[key], separate[key])
        self.assertEqual(panel["results"][0]["sample_observation"]["alt_allele_count"], 1)
        self.assertEqual(panel["results"][1]["support_status"], "supported")
        self.assertEqual(panel["results"][3]["support_status"], "weak")
        self.assertEqual(panel["results"][4]["support_status"], "weak")
        counts = panel["evidence_envelope"]["observations"]["support_counts"]
        self.assertEqual(sum(counts.values()), len(targets))
        self.assertEqual(panel["evidence_envelope"]["answer_readiness"], "scoped_answer_only")

    def test_thresholds_and_unsupported_panel(self):
        panel = self.tool(OP, alleles=[allele(23), allele(51)], min_depth=60, min_gq=80)
        self.assertEqual(panel["quality_thresholds"], {"min_depth": 60, "min_genotype_quality": 80})
        self.assertEqual([row["support_status"] for row in panel["results"]], ["weak", "weak"])
        self.assertEqual(panel["evidence_envelope"]["finding_state"], "not_assessed")
        self.assertEqual(panel["evidence_envelope"]["answer_readiness"], "cannot_answer_yet")

    def test_complete_result_and_individual_findings_are_reusable(self):
        db = self.genomi_home / "review.sqlite"
        output = self.genomi_home / "review.json"
        targets = [allele(42), allele(42, "T"), allele(23, alt="g", ref="a", chrom="chr1"), allele(42)]
        result = self.tool(OP, alleles=targets, db=str(db), output=str(output))
        saved = json.loads(output.read_text())
        self.assertEqual(saved["agi_snapshot_id"], result["agi_snapshot_id"])
        self.assertEqual([r["variant"] for r in saved["results"]], targets)
        for target in targets:
            record = query_genotype_support(db, **target)
            self.assertEqual(record["count"], 1)
            self.assertEqual(record["latest"]["support_status"], "supported")
        self.assertEqual(query_genotype_support(db, **allele(23))["count"], 1)
        self.assertEqual(result["agi_snapshot_id"], context.active_agi_record()["agi_snapshot_id"])

    def test_conflicting_calls_and_record_limits_are_visible(self):
        panel = self.tool(OP, alleles=[allele(101), allele(115)])
        first, second = panel["results"]
        self.assertEqual(first["support_status"], "unknown")
        self.assertEqual({r["genotype"] for r in first["matched_records"]}, {"0/1", "1/1"})
        self.assertEqual(second["support_status"], "unknown")
        self.assertTrue(second["matched_records_truncated"])

    def test_reference_pending_prevents_positive_panel_envelope(self):
        panel = call_operation(OP, {"alleles": [allele(23)]})
        envelope = measured_envelope(OP, dict(panel, reference_pending=True))
        self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
        self.assertEqual(envelope["finding_state"], "not_assessed")

    def test_full_panel_arrives_in_order(self):
        targets = [allele(pos) for pos in range(100, 0, -1)]
        rows = self.tool(OP, alleles=targets)["results"]
        self.assertEqual([row["variant"] for row in rows], targets)
        self.assertEqual(rows[-23]["support_status"], "supported")

    def test_bad_input_fails_before_writing_a_partial_panel(self):
        db = self.genomi_home / "invalid.sqlite"
        output = self.genomi_home / "invalid.json"
        valid = allele(23)
        for params in [
            {"alleles": []}, {"alleles": [valid] * 101}, {"alleles": [valid], "chrom": "1"},
            {"alleles": [valid], **valid}, {"alleles": [valid, allele(0)]},
            {"alleles": [valid, allele(42, "G\n")]},
            {"alleles": [valid, allele(42, "a")]}, {"alleles": [valid, allele(42, "T,G")]},
            {"alleles": [valid, {"chrom": "1", "pos": 23}]},
            {"alleles": [valid, dict(valid, agi_id="other")]}, {"alleles": [valid], "min_depth": -1},
        ]:
            with self.subTest(params=params), self.assertRaises(OperationError) as error:
                call_operation(OP, {**params, "db": str(db), "output": str(output)})
            self.assertEqual(error.exception.code, "invalid_params")
        self.assertFalse(db.exists())
        self.assertFalse(output.exists())

    def test_failed_later_insert_rolls_back_the_whole_panel(self):
        db = Path(self.genomi_home) / "transaction.sqlite"
        init_evidence_db(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("""
                create trigger stop_second before insert on genotype_support
                when new.pos = 42 begin select raise(abort, 'write refused'); end
            """)
        with pytest.raises((sqlite3.IntegrityError, OperationError), match="write refused"):
            call_operation(OP, {"alleles": [allele(23), allele(42)], "db": str(db)})
        self.assertEqual(query_genotype_support(db, **allele(23))["count"], 0)
