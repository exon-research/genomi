from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.pharmacogenomics.pharmcat import run_pharmcat
from genomi.operations import call_operation
from genomi.runtime import context as runtime_context

from tests.pharmcat_test_support import (
    _escaped_header_vcf_text,
    _REAL_JAVA_RUNTIME_AVAILABLE,
    _REAL_PHARMCAT_JAR,
)


@unittest.skipUnless(
    _REAL_PHARMCAT_JAR and _REAL_JAVA_RUNTIME_AVAILABLE,
    "real PharmCAT jar integration requires a managed pharmcat.jar (or PHARMCAT_JAR) and java",
)
class RealPharmCATJarTests(unittest.TestCase):
    """Run the genuine PharmCAT jar against a realistic escaped-quote header.

    This is the only coverage that exercises the actual failure mode: a real
    consumer/WGS header with bcftools backslash escapes parsed by PharmCAT's own
    Java parser. A regression in header sanitization fails here with PharmCAT's
    "character to be escaped is missing" parse error.
    """

    def setUp(self) -> None:
        self._home_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._home_tmp.cleanup)
        self._env = patch.dict(
            os.environ,
            {
                "GENOMI_HOME": str(Path(self._home_tmp.name) / "genomi-home"),
                "GENOMI_CONTEXT": "",
                "GENOMI_SESSION_ID": "",
                "GENOMI_MCP_BACKGROUND": "0",
                **{name: "" for name in runtime_context.AGENT_SESSION_ENVS},
            },
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_sparse_calls_keep_matcher_coverage_and_only_observed_evidence(self) -> None:
        root = Path(self._home_tmp.name)
        vcf = root / "sparse.vcf"
        vcf.write_text(
            "##fileformat=VCFv4.2\n##reference=GRCh38\n##contig=<ID=chr16,length=90338345>\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tTEST\n"
            "chr16\t31096368\trs9923231\tC\tT\t80\tPASS\t.\tGT\t0/1\n",
            encoding="utf-8",
        )
        parsed = call_operation("genomi.parse_source", {"source": str(vcf), "genome_build": "GRCh38"})
        out = root / "artifacts"
        caller = root / "caller"
        caller.mkdir()
        jar = Path(_REAL_PHARMCAT_JAR).absolute()
        with chdir(caller):
            result = run_pharmcat(
                agi_path=parsed["outputs"]["agi_path"],
                output_dir="../artifacts",
                base_filename="sparse",
                mode="jar",
                pharmcat_jar=os.path.relpath(jar),
                timeout_seconds=600,
            )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["execution"]["version_probe"]["status"], "completed")
        self.assertEqual(list(caller.iterdir()), [])
        raw = json.loads((out / "sparse.match.json").read_text(encoding="utf-8"))
        missing = {
            (p["chromosome"], p["position"])
            for gene in raw["results"]
            for p in gene["matchData"]["missingPositions"]
        }
        self.assertGreater(len(missing), 0)
        self.assertEqual(result["interpretation_readiness"]["missing_pgx_position_count"], len(missing))
        self.assertEqual({r["gene"] for r in result["sample_pgx_matrix"]["rows"]}, {"VKORC1"})
        self.assertEqual({p["target"]["gene"] for p in result["record_research_payloads"]}, {"VKORC1"})
        imported = call_operation("pharmacogenomics.import_pharmcat_artifacts", {"output_dir": str(out), "base_filename": "sparse"})
        self.assertEqual(imported["sample_pgx_matrix"], result["sample_pgx_matrix"])
        self.assertEqual(imported["interpretation_readiness"], result["interpretation_readiness"])

    def test_real_jar_parses_escaped_quote_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vcf = Path(tmp) / "escaped.vcf"
            vcf.write_text(_escaped_header_vcf_text(), encoding="utf-8")
            parsed = call_operation("genomi.parse_source", {"source": str(vcf)})
            agi_path = Path(parsed["outputs"]["agi_path"])
            output = Path(tmp) / "pharmcat"

            result = run_pharmcat(
                agi_path=agi_path,
                output_dir=output,
                base_filename="escaped",
                mode="jar",
                pharmcat_jar=_REAL_PHARMCAT_JAR,
                timeout_seconds=600,
            )

            # The matcher input must be backslash-free, and PharmCAT must get past
            # metadata parsing — i.e. NOT the "character to be escaped" crash.
            input_header = [
                line
                for line in (output / "escaped.pharmcat-input.vcf").read_text(encoding="utf-8").splitlines()
                if line.startswith("##")
            ]
            self.assertNotIn("\\", "\n".join(input_header))

        stderr_tail = (result.get("execution") or {}).get("stderr_tail") or ""
        self.assertNotIn("character to be escaped", stderr_tail)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["execution"]["returncode"], 0, result)
        self.assertTrue(result["interpretation_readiness"]["has_report_artifact"], result)

        # Guard the real-format calls-only parse.
        calls = result["artifacts"]["calls_only"]
        for row in calls["rows"]:
            self.assertIn("Gene", row, result)


if __name__ == "__main__":
    unittest.main()
