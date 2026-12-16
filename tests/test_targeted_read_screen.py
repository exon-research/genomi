"""Synthetic AGI, FASTQs, reference and ClinVar through the regular screening operation."""
import gzip
from pathlib import Path
import random

import pysam

from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation, OperationError
from genomi.runtime.job_context import operation_context_fingerprint
from genomi.runtime.paths import genomi_data_root
from tests.test_rare_variants import RareVariantTestCase, SINGLE, VCF_HEADER, _clinvar_row

SCREEN = "rare_variants.screen_secondary_findings"


class TargetedScreenTests(RareVariantTestCase):
    def setUp(self):
        super().setUp()
        home = genomi_data_root()
        ref = home / "reference" / "GRCh38" / "hg38.fa"
        ref.parent.mkdir(parents=True)
        rng = random.Random(1031)
        sequences = {c: "".join(rng.choices("ACGT", k=1000)) for c in [*range(1, 23), "X"]}
        ref.write_text("".join(f">chr{c}\n{seq}\n" for c, seq in sequences.items()))
        pysam.faidx(str(ref))
        def bases(seq, pos):
            base = seq[pos-1]
            return base, next(b for b in "ACGT" if b != base)
        def window(seq, pos, base):
            return seq[pos-22:pos-1] + base + seq[pos:pos+21]
        calls, reads = [], []
        for c in range(1, 23):
            seq = sequences[c]
            for pos in range(100, 900, 100):
                base, alt = bases(seq, pos)
                het = (pos // 100) % 2
                gt = "0/1" if het else "1/1"
                calls.append(f"{c} {pos} . {base} {alt} 90 PASS . GT:DP:GQ {gt}:32:99")
                reads.extend([window(seq, pos, alt)]*10 + [window(seq, pos, base if het else alt)]*10)
        seq = sequences["X"]
        base, alt = bases(seq, 500)
        calls.append(f"X 500 . {base} <NON_REF> . PASS END=530 GT:DP:GQ:MIN_DP 0:19:55:8")
        self._parse("test.g.vcf", VCF_HEADER + "".join(r.replace(" ", "\t")+"\n" for r in calls))
        cv = home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        cv.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(cv, "wt") as out:
            out.write("##fileformat=VCFv4.2\n##fileDate=2026-01-01\n##source=ClinVar\n")
            out.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            out.write(_clinvar_row("X",500,1,base,alt,"Pathogenic",SINGLE,"GLA","SO:0001583|missense_variant")+"\n")
        reads.extend([window(seq, 500, alt)]*4 + [window(seq, 500, base)]*12)
        self.paths = ["private.1.fq.gz", "private.2.fq.gz"]
        for mate, path in enumerate(self.paths, 1):
            with gzip.open(path, "wt") as out:
                for i, read in enumerate(reads):
                    out.write(f"@read{i}/{mate}\n{read}\n+\n{'I'*len(read)}\n")

    def test_read_evidence_preserves_screen_and_replay_checks_input_pair(self):
        before = call_operation(SCREEN, {})
        params = {"fastq_pair": self.paths}
        snapshot = operation_context_fingerprint(SCREEN, params)
        result = call_operation("genomi.invoke", {"tool": SCREEN, "params": params})
        self.assertEqual(before["genes"], result["genes"])
        self.assertEqual(result["findings"], [])
        report = result["read_review"]
        self.assertEqual(report["identity_check"]["compared_site_count"], 176)
        self.assertEqual(report["agi_snapshot_id"], snapshot["agi_snapshot_id"])
        self.assertEqual(report["candidate_count"], 1)
        row, = report["rows"]
        self.assertEqual((row["gene"], row["reference_pairs"], row["alternate_pairs"]), ("GLA", 12, 4))
        self.assertEqual(result["evidence_envelope"]["observations"]["candidates_with_alternate_read_support"], 1)
        self.assertEqual(present_result(SCREEN, result)["read_review"]["rows"], [row])
        Path(self.paths[0]).write_bytes(b"@truncated")
        self.assertNotEqual(snapshot, operation_context_fingerprint(SCREEN, params))
        with self.assertRaises(OperationError) as caught:
            call_operation(SCREEN, params)
        self.assertEqual(caught.exception.code, "read_review_failed")
