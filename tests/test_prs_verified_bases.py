"""Public tool and reader contracts for reference-block evidence in additive scores."""

import gzip
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.dosage import dosage_for_variants
from genomi.active_genome_index.primary_reference import PrimaryReference
from genomi.operations import call_operation
from genomi.runtime import context
from genomi.runtime.primary_sequences import PRIMARY
from genomi.tables import GenomeTables
from tests.support.capabilities.prs_contract import (
    PolygenicScoreTestBase,
    insert_prs_record,
    memory_prs_index,
    score_variant,
)
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

AUDIT = "prs.check_score_overlap"
SCORE = "prs.calculate_score"
ID = "PGS900094"


def fingerprint(sequence):
    return len(sequence), hashlib.md5(sequence, usedforsecurity=False).hexdigest()


class ReferenceTermTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def setUp(self):
        super().setUp()
        self.folder = Path(self._home_tmp.name)
        self.fasta = self.folder / "test.fa.gz"
        self.fasta.write_bytes(gzip.compress(b">chr2 description\nTGC\n>1\nacg\ntna\n"))
        self.enterContext(
            patch.dict(
                PRIMARY["GRCh38"],
                {
                    "1": fingerprint(b"ACGTNA"),
                    "2": fingerprint(b"TGC"),
                },
            )
        )

    def prepare(self):
        vcf = self.folder / "sample.g.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n"
            '##INFO=<ID=END,Number=1,Type=Integer,Description="Block end">\n'
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Genotype quality">\n'
            '##FORMAT=<ID=MIN_DP,Number=1,Type=Integer,Description="Minimum depth">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            "chr1\t1\t.\tA\t<NON_REF>\t.\tPASS\tEND=5\tGT:MIN_DP:GQ\t0/0:21:70\n"
            "chr2\t1\t.\tT\t<NON_REF>\t.\tPASS\tEND=3\tGT:MIN_DP:GQ\t0|0:19:55\n"
        )
        create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
        self._select_approved_agi(vcf)
        score = self.folder / "weights.tsv"
        score.write_text(
            "#HmPOS_build=GRCh38\n"
            "hm_chr\thm_pos\teffect_allele\tother_allele\teffect_weight\n"
            "chr1\t2\tC\tA\t1.5\n"
            "2\t3\tT\tC\t-3\n"
            "1\t2\tA\tC\t2\n"
            "1\t5\tT\tG\t-5\n"
            "1\t6\tA\tG\t1\n"
        )
        imported = call_operation(
            "prs.import_scoring_file",
            {
                "pgs_id": ID,
                "scoring_file": str(score),
                "genome_build": "GRCh38",
            },
        )
        self.assertEqual(imported["status"], "completed")
        return dict(pgs_id=ID, min_score_variants=2)

    def test_selection_export_replay_and_raw_score_share_evidence(self):
        params = self.prepare()
        original = self.tool(AUDIT, **params, limit=1)
        self.assertEqual(original["sample_qc"]["matched_variant_count"], 0)
        (retry,) = [a for a in original["next_actions"] if a.get("operation") == AUDIT]
        self.assertEqual(retry["required_params"], ["reference_fasta"])
        path = self.folder / "review.json"
        settings = {**retry["params"], "reference_fasta": str(self.fasta)}
        audit = self.tool(AUDIT, **settings, output=str(path), limit=1)
        qc = audit["sample_qc"]
        self.assertEqual(qc["matched_variant_count"], 3)
        self.assertEqual(qc["reference_fasta"]["resolved_term_count"], 3)
        self.assertEqual(
            qc["reference_fasta"]["sequence_md5"],
            {
                "1": fingerprint(b"ACGTNA")[1],
                "2": fingerprint(b"TGC")[1],
            },
        )
        self.assertIn(
            "local_reference_fasta",
            audit["evidence_envelope"]["coverage"]["consulted_sources"],
        )
        saved = json.loads(path.read_bytes())
        self.assertEqual(saved["sample_qc"], qc)
        rows = saved["score_terms"]["rows"]
        self.assertEqual([r["pos"] for r in rows], [2, 3, 2, 5, 6])
        self.assertEqual([r["effect_allele_dosage"] for r in rows[:3]], [2, 0, 0])
        self.assertEqual(
            [r["reason"] for r in rows[3:]],
            ["unresolved_reference_base", "no_record_at_locus"],
        )
        observed = rows[0]["sample_record"]
        self.assertEqual(
            (observed["pos"], observed["end"], observed["ref"]), (1, 5, "A")
        )
        self.assertEqual(
            (observed["reference_base"], observed["reference_base_source"]),
            ("C", "verified_fasta"),
        )
        following = self.tool(
            AUDIT, **settings, cursor=audit["score_terms"]["next_cursor"]
        )
        self.assertEqual(following["score_terms"]["rows"], rows[1:])
        stale = self.tool(
            AUDIT, **params, cursor=audit["score_terms"]["next_cursor"], error=True
        )
        self.assertEqual(stale["error"], "invalid_params")
        (calculate,) = [a for a in audit["next_actions"] if a.get("operation") == SCORE]
        self.assertEqual(calculate["required_params"], ["reference_fasta"])
        result = self.tool(
            SCORE, **calculate["params"], reference_fasta=str(self.fasta)
        )
        self.assertEqual(result["sample_qc"], qc)
        self.assertEqual(result["score_result"]["raw_weighted_score"], 3)
        (inspect,) = [a for a in result["next_actions"] if a.get("operation") == AUDIT]
        self.assertEqual(inspect["required_params"], ["reference_fasta"])
        with GenomeTables(workspace=self.folder) as data:
            table = data.check_score_overlap(
                ID, reference_fasta=str(self.fasta), min_score_variants=2
            )
            self.assertEqual(list(table), rows)
        context.revoke_agi_access(agi_id=settings["agi_id"])
        denied = self.tool(AUDIT, **settings, error=True)
        self.assertEqual(denied["error"], "active_genome_index_approval_required")

    def test_only_verified_sequences_and_present_contigs_can_support_calls(self):
        params = self.prepare()
        path = self.folder / "subset.fa"
        path.write_bytes(b">1 description\nACGTNA\n")
        # A stale or unrelated random access index must not supply sequence.
        path.with_suffix(".fa.fai").write_text("1\t6\t0\t6\t7\n")
        result = self.tool(AUDIT, **params, reference_fasta=str(path))
        self.assertEqual(
            result["sample_qc"]["reference_fasta"]["resolved_term_count"], 2
        )
        self.assertEqual(
            result["score_terms"]["rows"][1]["reason"], "unresolved_reference_base"
        )
        for raw in (
            b">1\nACGTNC\n",
            b">1\nACGTN\n",
            b">2\nTGCA\n",
            b">1\nACGTNA\n>chr1\nACGTNA\n",
            b">chr1_alt\nACGTNA\n",
            b">3\nACGTNA\n",
            b"ACGTNA\n",
            b"",
            b"\x1f\x8b\x00",
            gzip.compress(b">2\nTGC\n")[:-4],
        ):
            with self.subTest(raw=raw):
                path.write_bytes(raw)
                target = self.folder / "invalid.json"
                bad = self.tool(
                    AUDIT,
                    **params,
                    reference_fasta=str(path),
                    output=str(target),
                    error=True,
                )
                self.assertEqual(bad["error"], "invalid_params")
                self.assertFalse(target.exists())
        path.unlink()
        missing = self.tool(SCORE, **params, reference_fasta=str(path), error=True)
        self.assertEqual(missing["error"], "invalid_params")

    def test_block_and_panel_guards(self):
        db = memory_prs_index()
        self.addCleanup(db.close)
        insert_prs_record(db, pos=1, ref="A", alt="<NON_REF>", genotype="0")
        db.execute("update records set end=6, depth=24, genotype_quality=20")

        def query(effect="C", other="A", pos=2, **props):
            term = {
                **score_variant(pos=pos, effect_allele=effect, other_allele=other),
                **props,
            }
            return dosage_for_variants(
                db, [term], reference=PrimaryReference(self.fasta, "GRCh38")
            )[0]

        self.assertEqual(query()["effect_allele_dosage"], 1)
        self.assertEqual(query("A", "C")["effect_allele_dosage"], 0)
        self.assertEqual(query("C", "C")["reason"], "identical_score_alleles")
        for model in [("C", "CT"), ("C", ""), ("T", "I")]:
            self.assertEqual(query(*model)["reason"], "unresolved_reference_base")
        self.assertEqual(query("G", "T")["reason"], "reference_mismatch")
        self.assertEqual(
            query(palindromic=True, harmonized=False)["status"], "excluded"
        )
        self.assertEqual(query(reference_allele="A")["reason"], "reference_mismatch")
        for change, reason in [
            ("ref='T'", "reference_mismatch"),
            ("genotype_quality=0", "unconfirmed_reference_block"),
            ("genotype_quality=null", "unconfirmed_reference_block"),
            ("depth=0", "zero_depth_reference_block"),
            ("depth=null", "unconfirmed_reference_block"),
            ("filter='bad'", "filter_fail"),
            ("format='GT:FT', sample='0:bad'", "genotype_filter_fail"),
            ("end=7", "unresolved_reference_base"),
        ]:
            with self.subTest(change=change):
                db.execute("savepoint example")
                db.execute("update records set " + change)
                self.assertEqual(query()["reason"], reason)
                db.execute("rollback to example")
                db.execute("release example")
        for gt in ("|0", "/0/0", "|0|0"):
            db.execute("update records set genotype=?", (gt,))
            self.assertEqual(query()["effect_allele_dosage"], gt.count("0"))
        db.execute("update records set offset=99, genotype='0'")
        insert_prs_record(db, pos=2, ref="C", alt="A", genotype="1")
        self.assertEqual(query()["reason"], "conflicting_genotype_calls")
        db.execute("update records set ref='A', alt='C' where pos=2")
        self.assertEqual(query()["reason"], "conflicting_genotype_calls")
        db.execute("delete from records where pos=1")
        self.assertEqual(query()["reason"], "reference_mismatch")

    def test_order_duplicates_and_distinct_bases_across_a_large_panel(self):
        db = memory_prs_index()
        self.addCleanup(db.close)
        insert_prs_record(db, pos=1, ref="A", alt="<NON_REF>", genotype="0|0")
        db.execute("update records set end=6, depth=32, genotype_quality=44")
        first = score_variant(pos=2, effect_allele="C", other_allele="G")
        second = score_variant(pos=3, effect_allele="C", other_allele="G")
        terms = [
            {**(first if i % 2 else second), "variant_index": i} for i in range(33001)
        ]
        reference = PrimaryReference(self.fasta, "GRCh38")
        results = dosage_for_variants(db, terms, reference=reference)
        self.assertEqual(len(results), len(terms))
        self.assertTrue(
            all(
                row["variant_index"] == i
                and row["effect_allele_dosage"] == 2 * (i % 2)
                and row["record"]["reference_base"] == ("C" if i % 2 else "G")
                for i, row in enumerate(results)
            )
        )
        query = dosage_for_variants(db, [first, second])
        self.assertEqual(
            [row["reason"] for row in query], ["unresolved_reference_base"] * 2
        )
