"""Run provenance must survive reuse of a PharmCAT output directory."""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.pharmacogenomics.pharmcat import import_pharmcat_artifacts, run_pharmcat
from genomi.operations import call_operation
from genomi.runtime import context
from tests.pharmcat_test_support import _REAL_JAVA_RUNTIME_AVAILABLE, _REAL_PHARMCAT_JAR


def _match(sample, call, **metadata):
    return {
        "metadata": {"sampleId": sample, "genomeBuild": "GRCh38", **metadata},
        "results": [{"gene": "VKORC1", "diplotypes": [{"name": call}]}],
    }


class PharmCATSelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "output"
        self.out.mkdir()
        env = patch.dict(os.environ, {
            "GENOMI_HOME": str(self.root / "home"), "GENOMI_CONTEXT": "",
            "GENOMI_SESSION_ID": "", "GENOMI_MCP_BACKGROUND": "0",
            **{name: "" for name in context.AGENT_SESSION_ENVS},
        })
        env.start()
        self.addCleanup(env.stop)

    def parse(self, sample, gt):
        path = self.root / f"{sample}.vcf"
        path.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n##contig=<ID=chr16,length=90338345>\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample}\n"
            f"chr16\t31096368\trs9923231\tC\tT\t80\tPASS\t.\tGT\t{gt}\n",
            encoding="utf-8",
        )
        return call_operation("genomi.parse_source", {
            "source": str(path), "genome_build": "GRCh38",
        })["outputs"]["agi_path"]

    def run_pipeline(self, agi, runner, **params):
        with patch("genomi.capabilities.pharmacogenomics.pharmcat.subprocess.run", side_effect=runner):
            return run_pharmcat(
                agi_path=agi, mode="pipeline", pipeline_command="synthetic_pipeline",
                base_filename="run", output_dir=self.out, probe_version=False, **params,
            )

    def reimport(self):
        return import_pharmcat_artifacts(output_dir=self.out, base_filename="run")

    def assert_blocked(self, result, status):
        self.assertEqual(result["status"], status)
        self.assertEqual(result["record_research_payloads"], [])
        self.assertEqual(result["sample_pgx_matrix"]["row_count"], 0)
        self.assertEqual(result["medication_review_targets"]["target_count"], 0)

    def test_wrappers_use_caller_paths_and_discard_probe_and_run_logs(self):
        agi = self.parse("Alpha", "0/1")
        wrapper = self.root / "wrapper"
        wrapper.write_text(
            r'''#!/usr/bin/env python3
import gzip
import os
import sys
from pathlib import Path

def argument(flag):
    return Path(sys.argv[sys.argv.index(flag) + 1])

Path("pharmcat.log").write_text("wrapper log")
print(Path.cwd())
assert Path(os.environ["PHARMCAT_JAR"]).read_text() == "jar"
if "-jar" in sys.argv:
    assert argument("-jar").read_text() == "jar"
if "--version" in sys.argv:
    sys.exit(0)
if "-jar" in sys.argv:
    assert argument("-po").read_text().startswith("CYP2D6")
vcf = argument("-vcf") if "-jar" in sys.argv else Path(sys.argv[1])
assert vcf.is_file()
assert argument("-S").read_text() == "Alpha"
assert argument("-sm").read_text() == "{}"
output = argument("-o")
(output / "pharmcat.report.tsv").write_text("Gene\tSource Diplotype\nVKORC1\tC/T\n")
(output / "pharmcat.log").write_text("stage log")
(output / "pharmcat.log.1").write_text("rotated stage log")
(output / "pharmcat.debug.txt").write_text("sample diagnostics")
(output / "pharmcat.scratch.vcf").write_bytes(vcf.read_bytes())
(output / "pharmcat.match.html").write_text("matcher")
(output / "pharmcat.match_warnings.txt").write_text("matcher warnings")
(output / "pharmcat.preprocessed.vcf.gz").write_bytes(gzip.compress(vcf.read_bytes()))
(output / "pharmcat.preprocessed.vcf.gz.csi").write_bytes(b"index")
''',
            encoding="utf-8",
        )
        wrapper.chmod(0o700)
        (self.root / "bin").mkdir()
        (self.root / "bin" / "test-java").symlink_to(wrapper)
        for folder in (self.root, self.out):
            (folder / "pharmcat.log").write_text("keep", encoding="utf-8")
            (folder / "pharmcat.log.1").write_text("keep rotated", encoding="utf-8")
        env = {"PATH": "bin" + os.pathsep + os.environ["PATH"], "PHARMCAT_JAR": "sample.jar"}
        with chdir(self.root), patch.dict(os.environ, env):
            Path("sample.jar").write_text("jar", encoding="utf-8")
            Path("sample ids").write_text("Alpha", encoding="utf-8")
            Path("metadata.json").write_text("{}", encoding="utf-8")
            Path("calls.tsv").write_text("CYP2D6\t*1/*4\tIntermediate Metabolizer\t1.0\n", encoding="utf-8")
            for mode, params in (
                ("pipeline", {"pipeline_command": "./wrapper"}),
                ("jar", {"java_command": "test-java", "outside_call_file": "calls.tsv"}),
            ):
                with self.subTest(mode=mode):
                    result = run_pharmcat(
                        agi_path=os.path.relpath(agi), output_dir="output", base_filename="pharmcat",
                        mode=mode, sample_file="sample ids", sample_metadata="metadata.json", **params,
                    )
                    execution = result["execution"]
                    self.assertEqual(result["status"], "completed", execution)
                    self.assertEqual(execution["version_probe"]["status"], "completed")
                    self.assertEqual(execution["command"].count("[hidden_private_path]"), 3 if mode == "jar" else 2)
                    for step in (execution["version_probe"], execution):
                        self.assertFalse(Path(step["stdout_tail"].strip()).exists())
                    for folder in (self.root, self.out):
                        self.assertEqual((folder / "pharmcat.log").read_text(encoding="utf-8"), "keep")
                        self.assertEqual((folder / "pharmcat.log.1").read_text(encoding="utf-8"), "keep rotated")
                    self.assertEqual({p.name for p in self.out.iterdir()}, {
                        "pharmcat.log", "pharmcat.log.1", "pharmcat.report.tsv", "pharmcat.match.html",
                        "pharmcat.match_warnings.txt", "pharmcat.preprocessed.vcf.gz",
                        "pharmcat.preprocessed.vcf.gz.csi", "pharmcat.pharmcat-input.vcf",
                        "pharmcat.pharmcat-input.vcf.genomi-manifest.json", "pharmcat.genomi-pharmcat.json",
                    })

    def test_missing_or_unlaunchable_executable_leaves_output_untouched(self):
        agi = self.parse("Alpha", "0/1")
        (self.out / "pharmcat.log").write_text("keep", encoding="utf-8")
        (self.root / "test.jar").write_bytes(b"jar")
        (self.root / "not-executable").write_bytes(b"no execute permission")
        with chdir(self.root):
            for params, probe in (
                ({"mode": "pipeline", "pipeline_command": "./missing"}, True),
                ({"mode": "jar", "java_command": "./not-executable", "pharmcat_jar": "test.jar"}, False),
            ):
                with self.subTest(mode=params["mode"]):
                    result = run_pharmcat(
                        agi_path=agi, output_dir="output", base_filename="pharmcat", probe_version=probe, **params,
                    )
                    self.assertEqual(result["status"], "explicit_pharmcat_executable_unavailable")
                    self.assertEqual(result["availability"]["mode"], "unavailable")
                    self.assertEqual(result["execution"]["version_probe"]["status"], "failed" if probe else "skipped")
                    self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, {"pharmcat.log": b"keep"})

    def test_explicit_and_automatic_inputs_share_one_identity(self):
        matcher = self.out / "run.match.json"
        matcher.write_text(json.dumps(_match("Alpha", "C/T")), encoding="utf-8")
        for path in (self.out / "other.report.tsv", self.root / "run.report.tsv"):
            with self.subTest(path=path):
                path.write_text("Gene\tSource Diplotype\nVKORC1\tT/T\n", encoding="utf-8")
                for params in ({"match_json": matcher}, {"output_dir": self.out, "base_filename": "run"}):
                    result = import_pharmcat_artifacts(**params, calls_only_tsv=path)
                    self.assert_blocked(result, "ambiguous_pharmcat_artifacts")

    def test_distinct_report_time_is_valid_but_distinct_matcher_metadata_is_not(self):
        matcher = self.out / "renamed.json"
        report = self.out / "report.json"
        data = _match("Alpha", "C/T", timestamp="2026-02-01T02:01:01Z", namedAlleleMatcherVersion="2.0.0")
        matcher.write_text(json.dumps(data), encoding="utf-8")
        for changes, expected in (
            ({}, "completed"),
            ({"sampleId": "alpha"}, "conflicting_pharmcat_samples"),
            ({"genomeBuild": "GRCh37"}, "conflicting_pharmcat_builds"),
            ({"timestamp": "2026-01-01T12:03:01Z"}, "conflicting_pharmcat_runs"),
            ({"namedAlleleMatcherVersion": "1.9.0"}, "conflicting_pharmcat_runs"),
        ):
            with self.subTest(changes=changes):
                report.write_text(json.dumps({
                    "timestamp": "2026-02-01T02:02:01Z",
                    "matcherMetadata": {**data["metadata"], **changes},
                    "drugs": {},
                }), encoding="utf-8")
                result = import_pharmcat_artifacts(match_json=matcher, report_json=report)
                if expected == "completed":
                    self.assertEqual(result["status"], expected)
                    self.assertEqual(result["sample_pgx_matrix"]["rows"][0]["diplotype"], "C/T")
                else:
                    self.assert_blocked(result, expected)

    def test_reimport_excludes_stale_files_and_rejects_modified_published_data(self):
        agi = self.parse("Beta", "1/1")
        stale = self.out / "run.report.tsv"
        stale.write_text("Gene\tSource Diplotype\nVKORC1\tC/T\n", encoding="utf-8")
        original = stale.read_bytes()

        def runner(command, **kwargs):
            output = Path(command[command.index("-o") + 1])
            (output / "run.match.json").write_text(json.dumps(_match("Beta", "T/T")), encoding="utf-8")
            (output / "run.preprocessed.vcf.gz.tbi").write_bytes(b"index")
            return subprocess.CompletedProcess(command, 0, "", "")

        current = self.run_pipeline(agi, runner, include_calls_only_tsv=False)
        self.assertEqual(current["status"], "completed")
        self.assertEqual(stale.read_bytes(), original)
        self.assertEqual((self.out / "run.preprocessed.vcf.gz.tbi").read_bytes(), b"index")
        self.assertEqual(self.reimport()["sample_pgx_matrix"], current["sample_pgx_matrix"])
        match = self.out / "run.match.json"
        self.assert_blocked(
            import_pharmcat_artifacts(match_json=match, calls_only_tsv=stale), "ambiguous_pharmcat_artifacts",
        )
        timestamp = match.stat().st_mtime_ns
        match.write_text(json.dumps(_match("Beta", "C/T")), encoding="utf-8")
        os.utime(match, ns=(timestamp, timestamp))
        self.assert_blocked(self.reimport(), "ambiguous_pharmcat_artifacts")

    def test_failed_and_mismatched_runs_preserve_previous_success(self):
        agi = self.parse("Alpha", "0/1")
        for sample, rc, expected in (
            ("Alpha", 0, "completed"), ("Beta", 1, "failed"), ("alpha", 0, "conflicting_pharmcat_samples"),
        ):
            with self.subTest(sample=sample, rc=rc):
                def runner(command, **kwargs):
                    output = Path(command[command.index("-o") + 1])
                    path = output / "run.match.json"
                    path.write_text(json.dumps(_match(sample, "C/T" if sample == "Alpha" else "T/T")), encoding="utf-8")
                    return subprocess.CompletedProcess(command, rc, "", "")

                result = self.run_pipeline(agi, runner)
                if expected == "completed":
                    self.assertEqual(result["status"], "completed")
                else:
                    self.assert_blocked(result, expected)
                self.assertEqual(self.reimport()["sample_pgx_matrix"]["rows"][0]["diplotype"], "C/T")
                self.assertTrue(all(p.is_file() for p in self.out.iterdir()))

    def test_matcher_build_must_agree_with_known_input_assembly(self):
        agi = self.parse("Alpha", "0/1")
        for build, expected in (("GRCh38.p14", "completed"), ("GRCh37", "conflicting_pharmcat_builds")):
            with self.subTest(build=build):
                def runner(command, **kwargs):
                    path = Path(command[command.index("-o") + 1]) / "run.match.json"
                    path.write_text(json.dumps(_match("Alpha", "C/T", genomeBuild=build)), encoding="utf-8")
                    return subprocess.CompletedProcess(command, 0, "", "")

                result = self.run_pipeline(agi, runner)
                self.assertEqual(result["status"], expected)
                self.assertEqual(self.reimport()["artifacts"]["named_allele_match_json"]["metadata"]["genome_build"], "GRCh38.p14")

    def test_failed_publication_restores_the_files_and_index(self):
        agi = self.parse("Alpha", "0/1")
        call = "C/T"

        def runner(command, **kwargs):
            path = Path(command[command.index("-o") + 1]) / "run.match.json"
            path.write_text(json.dumps(_match("Alpha", call)), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")

        first = self.run_pipeline(agi, runner)
        self.assertEqual(first["status"], "completed")
        original = {p.name: p.read_bytes() for p in self.out.iterdir()}
        call = "T/T"
        replace = Path.replace

        def interrupted(path, dest):
            if path.name == "run.pharmcat-input.vcf":
                raise OSError("Cannot publish the VCF")
            return replace(path, dest)

        with patch.object(Path, "replace", interrupted):
            self.assert_blocked(self.run_pipeline(agi, runner), "pharmcat_output_publication_failed")
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, original)
        self.assertEqual(self.reimport()["sample_pgx_matrix"], first["sample_pgx_matrix"])

    def test_overlapping_runs_read_their_own_input_and_only_publish_after_success(self):
        alpha = self.parse("Alpha", "0/1")
        beta = self.parse("Beta", "1/1")
        nested = []

        def runner(command, **kwargs):
            path = Path(command[1])
            output = Path(command[command.index("-o") + 1])
            if not nested:
                nested.append(None)
                nested[0] = self.run_pipeline(beta, runner)
            sample = next(line.split("\t")[-1] for line in path.read_text().splitlines() if line.startswith("#CHROM"))
            call = "C/T" if sample == "Alpha" else "T/T"
            (output / "run.match.json").write_text(json.dumps(_match(sample, call)), encoding="utf-8")
            if sample == "Alpha":
                self.assertEqual(self.reimport()["sample_pgx_matrix"], nested[0]["sample_pgx_matrix"])
            return subprocess.CompletedProcess(command, 0, "", "")

        first = self.run_pipeline(alpha, runner)
        for result, call in ((first, "C/T"), (nested[0], "T/T")):
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["sample_pgx_matrix"]["rows"][0]["diplotype"], call)
        self.assertEqual(self.reimport()["sample_pgx_matrix"], first["sample_pgx_matrix"])

    @unittest.skipUnless(_REAL_PHARMCAT_JAR and _REAL_JAVA_RUNTIME_AVAILABLE, "Needs local PharmCAT and Java")
    def test_real_jar_reusing_a_basename_with_a_different_reporter_selection(self):
        for sample, gt, calls in (("Alpha", "0/1", True), ("Beta", "1/1", False)):
            result = run_pharmcat(
                agi_path=self.parse(sample, gt), mode="jar", pharmcat_jar=_REAL_PHARMCAT_JAR,
                output_dir=self.out, base_filename="run", include_calls_only_tsv=calls,
                probe_version=False, timeout_seconds=600,
            )
            self.assertEqual(result["status"], "completed")
            imported = self.reimport()
            self.assertEqual(imported["sample_pgx_matrix"], result["sample_pgx_matrix"])
            self.assertEqual(imported["medication_review_targets"], result["medication_review_targets"])
            self.assertEqual(imported["interpretation_readiness"], result["interpretation_readiness"])
            self.assertEqual(imported["artifacts"]["calls_only"]["available"], calls)
