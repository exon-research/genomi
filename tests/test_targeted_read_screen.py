"""Synthetic AGI, FASTQs, reference and ClinVar through the regular screening operation."""
import gzip
from pathlib import Path
import random
import shutil

import pysam

from genomi.active_genome_index.source_intake import projection
from genomi.interfaces.presentation import present_result
from genomi.operations import call_operation, OperationError
from genomi.runtime.job_context import operation_context_fingerprint
from genomi.runtime.paths import genomi_data_root
from tests.support.matrix.clinvar_release import assert_unassessed_profiles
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

    def _assert_unavailable_projection(self, parsed):
        receipt = parsed["preservation"]
        reads, = [r for r in receipt["input_scope"] if r["format"] == "fastq"]
        self.assertIn(reads["genome_track"], {"missing_projection_engine", "missing_aligner"})
        self.assertEqual(reads["genome_track"], projection.method())
        self.assertIn("inspect_reads", receipt["offline_operations"])
        self.assertNotIn("query_retained_position_counts", receipt["offline_operations"])

    def test_block_minimum_projection_keeps_screen_intact(self):
        baseline = call_operation(SCREEN, {})
        defaults = {d["parameter"]: d["value"] for d in baseline["defaults_applied"]}
        self.assertEqual((defaults["min_block_depth"], defaults["min_read_depth"]), (10, 10))
        for floor, expected in [(8, 1), (9, 0)]:
            result = call_operation("genomi.invoke", {"tool": SCREEN, "params": {"min_block_depth": floor}})
            coverage = result["evidence_envelope"]["coverage"]
            self.assertEqual(coverage["assessed_variant_count"], 0)
            projection = coverage["block_depth_sensitivity"]
            self.assertEqual(projection, {"min_block_depth": floor, "assessed_variant_count": expected})
            gene = next(g for g in result["genes"] if g["gene"] == "GLA")
            self.assertEqual(gene["block_depth_sensitivity"]["assessed_variant_count"], expected)
            self.assertEqual(result["findings"], baseline["findings"])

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

    def test_append_preserves_target_observations_without_originals(self):
        from tests.test_agi_extension import selected
        before = call_operation(SCREEN, {})
        parent = selected()
        result = call_operation("genomi.parse_source", {"source": {
            "base_agi_snapshot_id": parent, "members": [{"path": p} for p in self.paths]}})
        self.assertEqual(result["status"], "completed")
        for path in self.paths:
            Path(path).unlink()
        snapshot = selected()
        current = call_operation(SCREEN, {"compare_thresholds": False})
        for original, reviewed in zip(before["genes"], current["genes"], strict=True):
            self.assertEqual({key: reviewed[key] for key in original}, original)
        compared = call_operation("genomi.invoke", {"tool": SCREEN, "params": {"compare_thresholds": True}})
        self.assertEqual(compared["genes"], current["genes"])
        self.assertEqual(compared["findings"], current["findings"])
        self.assertEqual(compared["read_review"]["rows"], current["read_review"]["rows"])
        coverage = current["evidence_envelope"]["coverage"]
        assert_unassessed_profiles(self, compared, has_read_assessments="technical_assessment" in coverage)
        report = current["read_review"]
        self.assertEqual(report["agi_snapshot_id"], snapshot)
        self.assertEqual(report["identity_check"]["compared_site_count"], 176)
        row, = report["rows"]
        self.assertEqual((row["reference_pairs"], row["alternate_pairs"]), (12, 4))
        facts = call_operation("active_genome_index.verify_integrity", {"agi_snapshot_id": snapshot})
        self.assertEqual(facts["integrity"], "verified")
        examples = call_operation("active_genome_index.inspect_reads", {
            "agi_snapshot_id": snapshot, "member": report["member"], "region": "X:500-500", "limit": 3,
        })
        self.assertEqual(examples["retained_pairs"], 16)
        self.assertEqual(len(examples["examples"]), 3)
        self.assertEqual(examples["panel"]["alleles"][0]["alternate_pairs"], 4)
        params = {k: row[k] for k in ("chrom", "pos", "ref", "alt")}
        support = call_operation("active_genome_index.classify_genotype_support", params)
        self.assertEqual(support["read_panels"][0]["alleles"][0]["reference_pairs"], 12)
        if projection.method() == "minimap2_sr":
            # The short fragments may not produce usable alignments.
            # Regardless, their conflicting votes must keep the gap open.
            assessment = row["retained_assessment"]
            self.assertIn(assessment["state"], {"alternate_evidence", "insufficient_evidence"})
            self.assertEqual(support["retained_assessment"]["state"], assessment["state"])
            gene = next(g for g in current["genes"] if g["gene"] == "GLA")
            self.assertEqual(gene["technical_assessment"]["not_assessed_variant_count"], 1)
        else:
            self._assert_unavailable_projection(result)
            self.assertNotIn("retained_assessment", row)
            self.assertNotIn("retained_assessment", support)
        from genomi.runtime import context
        from genomi.active_genome_index.migration import agi_migration_needed
        from genomi.active_genome_index._agi_schema import SCHEMA_VERSION
        from tests.test_agi_portable import _export, _restore
        import os
        from unittest.mock import patch
        run = context.active_accessible_agi_record()
        self.assertFalse(agi_migration_needed(run["agi_path"], SCHEMA_VERSION))
        saved = _export(run)
        replacement = Path.cwd() / "replacement"
        shutil.copytree(genomi_data_root() / "resources", replacement / "resources")
        with patch.dict(os.environ, GENOMI_HOME=str(replacement)):
            restored = _restore(saved)
            backed = call_operation(SCREEN, {})["read_review"]
            self.assertEqual(backed["rows"], report["rows"])
            self.assertEqual(backed["agi_snapshot_id"], restored["agi_snapshot_id"])

    def test_haploid_reference_and_nearby_variant_after_originals_retired(self):
        from genomi.active_genome_index.paired_windows import reverse
        from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
        from genomi.runtime import context

        home = genomi_data_root()
        ref = home / "reference" / "GRCh38" / "hg38.fa"
        with pysam.FastaFile(str(ref)) as fasta:
            seq = fasta.fetch("chrX")

        def change(pos):
            return next(base for base in "ACGT" if base != seq[pos - 1])

        # Place the synthetic target in the GRCh38 non-pseudoautosomal X interval.
        offset = 3_000_000
        ref.write_text(ref.read_text().replace(">chrX\n", ">chrX\n" + "N" * offset))
        pysam.faidx(str(ref))
        # All targets have concordant reference reads. The last target's
        # exact-match window crosses a called variant in the supplied gVCF.
        targets = [
            ("X", offset + 500, seq[499], change(500)),
            ("X", offset + 510, seq[509:511], seq[509]),
            ("X", offset + 520, seq[519], seq[519] + next(b for b in "ACGT" if b not in seq[519:521])),
            ("X", offset + 550, seq[549], change(550)),
        ]
        calls = Path("blocks.g.vcf")
        autosomes = [r for r in Path("test.g.vcf").read_text().splitlines() if not r.startswith("X\t")]
        calls.write_text("\n".join(autosomes) + "\n" +
                         f"X\t{offset + 450}\t.\t{seq[449]}\t<NON_REF>\t.\tPASS\tEND={offset + 559}\tGT:DP:GQ:MIN_DP\t0:18:55:8\n"
                         f"X\t{offset + 560}\t.\t{seq[559]}\t{change(560)}\t.\tPASS\t.\tGT:DP:GQ\t1:25:60\n"
                         f"X\t{offset + 561}\t.\t{seq[560]}\t<NON_REF>\t.\tPASS\tEND={offset + 600}\tGT:DP:GQ:MIN_DP\t0:18:55:8\n")
        cv = home / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        with gzip.open(cv, "rt") as stream:
            header = [line for line in stream if line.startswith("#")]
        with gzip.open(cv, "wt") as out:
            out.writelines(header)
            for i, (chrom, pos, base, alt) in enumerate(targets, 1):
                out.write(_clinvar_row(chrom, pos, i, base, alt, "Pathogenic", SINGLE, "GLA",
                                        "SO:0001583|missense_variant" if len(base) == len(alt) == 1 else
                                        "SO:0001589|frameshift_variant") + "\n")
        for mate, path in enumerate(self.paths, 1):
            with gzip.open(path, "rt") as stream:
                # Keep all identity controls, replace only the 16 X-target pairs.
                records = stream.readlines()[:-16 * 4]
            with gzip.open(path, "wt") as stream:
                stream.writelines(records)
                for i, start in enumerate([*range(271, 279), *range(431, 439)]):
                    read = seq[start:start+150] if mate == 1 else reverse(seq[start+150:start+300].encode()).decode()
                    stream.write(f"@fragment{i}/{mate}\n{read}\n+\n{'I'*150}\n")
        parsed = call_operation("genomi.parse_source", {"source": {
            "members": [{"path": str(p)} for p in (calls, *self.paths)]},
            "genome_build": "GRCh38", "user_nickname": "Synthetic case"})
        self.assertEqual(parsed["status"], "completed")
        for original in (calls, ref, *self.paths):
            Path(original).unlink()
        run = context.active_accessible_agi_record()
        agi_reader = open_reader(run["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE, genome_build="GRCh38")
        report = call_operation(SCREEN, {})
        gene = next(row for row in report["genes"] if row["gene"] == "GLA")
        self.assertEqual(gene["not_assessed_reasons"], {"limited_reference_block_depth": 4})
        rows = report["read_review"]["rows"]
        self.assertEqual([(r["pos"], r["reference_pairs"]) for r in rows], [(a[1], 16) for a in targets])
        if projection.method() != "minimap2_sr":
            self._assert_unavailable_projection(parsed)
            for allele in targets:
                self.assertEqual(agi_reader.position_evidence(*allele[:2]), [])
            self.assertEqual(agi_reader.retained_assessments(targets), {})
            self.assertFalse(any("retained_assessment" in row for row in rows))
            return
        for allele in targets:
            panel, = agi_reader.position_evidence(*allele[:2])
            point, = panel["observations"]
            self.assertEqual(point["base_counts_forward_reverse"], {allele[2][0]: [8, 8]})
        assessed = agi_reader.retained_assessments(targets)
        self.assertEqual([r["retained_assessment"] for r in rows], [assessed[a] for a in targets])
        self.assertEqual(assessed[targets[0]]["state"], "reference_supported")
        self.assertEqual(assessed[targets[1]]["state"], "local_sequence_supported")
        self.assertEqual(assessed[targets[1]]["spanning_pairs"]["distinct_sequences"], 16)
        self.assertEqual(assessed[targets[1]]["indel_limitation"], "shiftable_indel")
        self.assertEqual(assessed[targets[0]]["reference_block_minimum"], 8)
        self.assertEqual(assessed[targets[0]]["minimum_depth"], 16)
        self.assertEqual([r["q20_depth"] for r in report["site_depths"]], [16, 16, 16, 16])
        self.assertEqual(report["sensitivity"]["state"], "compared")
        limited = call_operation(SCREEN, {"min_read_depth": 17})
        self.assertEqual(limited["sensitivity"], report["sensitivity"])
        self.assertEqual(limited["evidence_envelope"]["coverage"]["site_depth"]["states"],
                         {"insufficient_site_depth": 4})
        self.assertEqual(limited["evidence_envelope"]["coverage"]["technical_assessment"]["assessed_variant_count"], 0)
        self.assertEqual(assessed[targets[2]]["state"], "indel_reference_supported")
        self.assertEqual(assessed[targets[2]]["local_genotype"], "0")
        self.assertEqual(assessed[targets[3]]["state"], "insufficient_evidence")
        self.assertEqual(gene["technical_assessment"]["assessed_variant_count"], 2)
        coverage = report["evidence_envelope"]["coverage"]["technical_assessment"]
        self.assertEqual(coverage["not_assessed_variant_count"], 2)
        for chrom, pos, base, alt in targets:
            support = call_operation("active_genome_index.classify_genotype_support", {
                "chrom": "chr" + chrom, "pos": pos, "ref": base, "alt": alt,
            })
            self.assertEqual(support["retained_assessment"]["state"], assessed[chrom, pos, base, alt]["state"])
            self.assertEqual(support["retained_assessment"]["criteria"], coverage["criteria"])

    def test_same_sample_confirmation_cannot_override_a_discordant_pair(self):
        from tests.test_agi_extension import selected
        parent = selected()
        for path in self.paths:
            with gzip.open(path, "rt") as f:
                lines = f.readlines()
            # Exchange homozygous and heterozygous sites by removing one
            # allele at all heterozygotes. Leave names and both mates valid.
            for i in range(0, 176, 2):
                for j in range(10, 20):
                    lines[(20*i + j)*4+1] = lines[20*i*4+1]
            with gzip.open(path, "wt") as f:
                f.writelines(lines)
        with self.assertRaises(OperationError) as error:
            call_operation("genomi.parse_source", {"source": {
                "base_agi_snapshot_id": parent, "confirm_same_sample": True,
                "members": [{"path": p} for p in self.paths]}})
        self.assertEqual(error.exception.details["reason"], "sample_fingerprint_mismatch")
        self.assertEqual(selected(), parent)

    def test_fresh_import_offline_repeat_tract_and_locus_scope(self):
        from genomi.active_genome_index import repeat_windows
        from genomi.active_genome_index.paired_windows import reverse
        from tests.test_agi_extension import selected
        from unittest.mock import patch
        ref = genomi_data_root() / "reference" / "GRCh38" / "hg38.fa"
        left = b"TACGAGAGCGATCGAACATCGACTATGA"
        right = b"AGTATGAGTTACGGTGTACGA"
        def tract(tg, t):
            return left + b"TG"*tg + b"T"*t + right
        lines = ref.read_bytes().splitlines()
        i = lines.index(b">chr7") + 1
        lines[i] = lines[i][:900] + tract(11, 7)
        ref.write_bytes(b"\n".join(lines) + b"\n")
        pysam.faidx(str(ref))
        a, b = tract(11, 7), tract(12, 5)
        for mate, path in enumerate(self.paths):
            with gzip.open(path, "ab") as out:
                for i, pair in enumerate([(a,a), (b,b), (a,b), (a,a)]):
                    seq = reverse(pair[1]) if mate else pair[0]
                    qual = (b"I" if i < 3 else b"!") * len(seq)
                    out.write(f"@extra{i}/{mate+1}\n".encode() + seq + b"\n+\n" + qual + b"\n")
        with patch.dict(repeat_windows._START, GRCh38=901+len(left)):
            result = call_operation("genomi.parse_source", {"source": {"members": [
                {"path": p} for p in ("test.g.vcf", *self.paths)]}, "genome_build":"GRCh38"})
            report, = result["preservation"]["retained_evidence"]["read_panels"]
            repeat = report["repeat"]
            self.assertEqual(repeat["tracts"], [{"tg":11, "poly_t":7, "pairs":1},
                                                {"tg":12, "poly_t":5, "pairs":1}])
            self.assertEqual((repeat["discordant_pairs"], repeat["low_quality_pairs"]), (1, 1))
            for path in (*self.paths, ref, "test.g.vcf"):
                Path(path).unlink()
            params = {"agi_snapshot_id": selected(), "member": report["member"]}
            obs = call_operation("active_genome_index.inspect_reads", dict(params, region="7:945-945"))
            self.assertEqual(obs["retained_pairs"], 4)
            self.assertEqual(obs["panel"]["repeat"], repeat)
            other = call_operation("active_genome_index.inspect_reads", dict(params, region="4:45-45"))
            self.assertEqual(other["coverage_state"], "out_of_scope_for_input")
            self.assertEqual(other["panel"], {})
            locus = call_operation("active_genome_index.classify_genotype_support",
                                   dict(chrom="7", pos=945, ref="T", alt="G"))
            self.assertEqual(locus["read_panels"][0]["repeat"], repeat)
            self.assertEqual(locus["support_status"], "unknown")

    def test_example_limit_preserves_counts_and_checks_payload_integrity(self):
        from contextlib import closing
        import sqlite3
        from genomi.active_genome_index import read_capture
        from genomi.runtime import context
        from tests.test_agi_extension import selected

        for path in self.paths:
            with gzip.open(path, "rt") as f:
                seq = f.readlines()[-3].strip()
            with gzip.open(path, "at") as f:
                for j in range(125):
                    f.write(f"@additional{j}/{path.split('.')[1]}\n{seq}\n+\n{'I'*len(seq)}\n")
        result = call_operation("genomi.parse_source", {"source": {
            "base_agi_snapshot_id": selected(), "members": [{"path": p} for p in self.paths]}})
        panel, = result["preservation"]["retained_evidence"]["read_panels"]
        self.assertEqual((panel["retained_pair_links"], panel["omitted_pair_links"]), (128, 13))
        row, = call_operation(SCREEN, {})["read_review"]["rows"]
        self.assertEqual((row["reference_pairs"], row["alternate_pairs"]), (137, 4))
        run = context.active_accessible_agi_record()
        with closing(sqlite3.connect(":memory:")) as db:
            with closing(sqlite3.connect(run["agi_path"])) as source:
                source.backup(db)
            tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
            read_capture.validate(db, tables)
            db.execute("update agi_read_pairs set payload=x'00' where fragment=1")
            with self.assertRaisesRegex(ValueError, "invalid_retained_fragment"):
                read_capture.validate(db, tables)

    def test_absent_public_library_keeps_repeat_status_separate(self):
        from tests.test_agi_extension import selected
        from unittest.mock import patch
        with patch("genomi.runtime.libraries.manager.installed_clinvar_digest", return_value=None):
            result = call_operation("genomi.parse_source", {"source": {
                "base_agi_snapshot_id": selected(), "members": [{"path": p} for p in self.paths]}})
        panel, = result["preservation"]["retained_evidence"]["read_panels"]
        self.assertEqual(panel["library"]["state"], "missing")
        self.assertEqual(panel["repeat"]["state"], "reference_unavailable")
        self.assertEqual(panel["allele_count"], 0)
        current = call_operation(SCREEN, {})["read_review"]
        self.assertEqual(current["unretained_target_count"], 1)

    def test_simple_tracts_are_available_offline_without_spanning_shortcuts(self):
        from copy import deepcopy
        from unittest.mock import patch
        from genomi.active_genome_index import read_capture, repeat_windows
        from genomi.active_genome_index.paired_windows import reverse
        from tests.test_agi_extension import selected

        ref = genomi_data_root() / "reference" / "GRCh38" / "hg38.fa"
        left, right = b"ACGTATACTTTGTGCAGTGCA", b"TAATGCTATGGCCCGATACCG"
        ref_tract = left + b"TA" * 6 + right
        other_tract = left + b"TA" * 7 + right
        interrupted = left + b"TA" * 3 + b"TG" + b"TA" * 2 + right
        lines = ref.read_bytes().splitlines()
        index = lines.index(b">chr2") + 1
        lines[index] = lines[index][:900] + ref_tract
        ref.write_bytes(b"\n".join(lines) + b"\n")
        pysam.faidx(str(ref))
        extra = [(ref_tract, ref_tract), (b"N" * 70, other_tract),
                 (ref_tract, other_tract), (interrupted, interrupted),
                 (ref_tract, ref_tract), (other_tract[:-10], other_tract[10:])]
        for mate, path in enumerate(self.paths):
            with gzip.open(path, "ab") as out:
                for i, pair in enumerate(extra):
                    seq = reverse(pair[1]) if mate else pair[0]
                    quality = (b"I" if i != 4 else b"!") * len(seq)
                    out.write(f"@additional{i}/{mate+1}\n".encode() + seq + b"\n+\n" + quality + b"\n")
        # Keep the coordinate small while checking the A(TA)nTAA convention.
        tiny = (("UGT1A1", "2", 99, 922, b"TA", 6), *repeat_windows._SIMPLE[1:])
        with patch.object(repeat_windows, "_SIMPLE", tiny):
            saved = call_operation("genomi.parse_source", {"source": {
                "base_agi_snapshot_id": selected(), "members": [{"path": p} for p in self.paths]}})
            panel, = saved["preservation"]["retained_evidence"]["read_panels"]
            for path in (*self.paths, ref):
                Path(path).unlink()
            snapshot = selected()
            region = call_operation("active_genome_index.inspect_reads", {
                "agi_snapshot_id": snapshot, "member": panel["mate"], "region": "chr2:932-932"})
            tract, = region["panel"]["short_repeats"]
            self.assertEqual((tract["gene"], tract["motif"], tract["pos"], tract["end"]),
                             ("UGT1A1", "TA", 922, 933))
            self.assertEqual(tract["tracts"], [{"units": 6, "pairs": 1}, {"units": 7, "pairs": 1}])
            self.assertEqual((tract["discordant_pairs"], tract["low_quality_pairs"], tract["other_pairs"]),
                             (1, 1, 1))
            self.assertEqual(region["retained_pairs"], 5)
            check = call_operation("active_genome_index.verify_integrity", {"agi_snapshot_id": snapshot})
            self.assertEqual(check["integrity"], "verified")
            altered = deepcopy(panel)
            altered["identity_check"]["compared_site_count"] += 1
            with self.assertRaisesRegex(ValueError, "invalid_read_identity"):
                read_capture._check_panel(altered, "GRCh38")
            altered = deepcopy(panel)
            altered["short_repeats"][0]["tracts"][0]["units"] = 65
            with self.assertRaisesRegex(ValueError, "invalid_repeat_observation"):
                read_capture._check_panel(altered, "GRCh38")

    def test_cftr_offline_pair_ranking_uses_full_anchor_for_both_mates(self):
        from unittest.mock import patch
        from genomi.active_genome_index import repeat_windows
        from genomi.active_genome_index.paired_windows import reverse
        from tests.test_agi_extension import selected

        ref = genomi_data_root() / "reference" / "GRCh38" / "hg38.fa"
        lines = ref.read_bytes().splitlines()
        index = lines.index(b">chr7") + 1
        chrom = lines[index]
        lines[index] = chrom[:900] + b"TG"*11 + b"T"*7 + chrom[929:]
        ref.write_bytes(b"\n".join(lines) + b"\n")
        pysam.faidx(str(ref))
        for mate, path in enumerate(self.paths):
            with gzip.open(path, "ab") as out:
                for i in range(9):
                    core = b"TG"*12 + b"T"*5 if i % 2 == 0 else b"TG"*11 + b"T"*7
                    read = chrom[790+i:900] + core + chrom[929:980]
                    qual = bytearray(b"I"*len(read))
                    if i == 7:
                        qual[110-i-8] = 33
                    if i == 8:
                        qual[110-i-3] = 33
                    if i % 4 < 2:
                        read, qual = reverse(read), qual[::-1]
                    if mate:
                        read = chrom[700+i:830+i]
                        qual = b"I"*len(read)
                    out.write(f"@repeat{i}/{mate+1}\n".encode()+read+b"\n+\n"+qual+b"\n")

        with patch.dict(repeat_windows._START, GRCh38=901):
            result = call_operation("genomi.parse_source", {"source": {"members": [
                {"path": p} for p in ("test.g.vcf", *self.paths)]}, "genome_build":"GRCh38"})
            panel, = result["preservation"]["retained_evidence"]["read_panels"]
            for path in (*self.paths, ref, "test.g.vcf"):
                Path(path).unlink()
            name = "active_genome_index.inspect_reads"
            params = dict(agi_snapshot_id=selected(), region="chr7:920-920", limit=1)
            observed = call_operation(name, dict(params, member=panel["mate"]))
            self.assertEqual(len(observed["examples"]), 1)
            self.assertTrue(observed["truncated"])
            self.assertEqual(observed["panel"]["repeat"], panel["repeat"])
            review = observed["repeat_review"]
            if projection.method() == "minimap2_sr":
                self.assertEqual(review["state"], "candidate_pair", review)
                self.assertEqual(review["candidate_pair"], [{"tg":12,"poly_t":5},{"tg":11,"poly_t":7}])
                self.assertEqual([sum(t["pairs"] for t in w["tracts"]) for w in review["windows"]], [7,8,9])
            else:
                self._assert_unavailable_projection(result)
                self.assertEqual(review, {"state": "unresolved", "reason": "missing_reference_track"})
            self.assertEqual(review, present_result(name, observed)["repeat_review"])
            self.assertEqual(review, call_operation(name, dict(params, member=panel["member"]))["repeat_review"])
