"""Passing VCF exports and PharmCAT preflight must agree with AGI call queries."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.export import export_variants
from genomi.operations import call_operation
from tests.support.runtime.genomi import GenomiRuntimeTestCase


def _vcf(path, samples, *rows):
    path.write_text(
        "##fileformat=VCFv4.3\n##reference=GRCh38\n##contig=<ID=chr1,length=248956422>\n"
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
        '##FORMAT=<ID=FT,Number=1,Type=String,Description="Sample filter">\n'
        f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{samples}\n"
        + "".join(f"chr1\t{pos}\t.\tA\tC\t.\t{filt}\t.\t{fmt}\t{calls}\n" for pos, filt, fmt, calls in rows)
    )
    return path


def _calls(path):
    rows = (line.split("\t") for line in path.read_text().splitlines() if not line.startswith("#"))
    return [(int(row[1]), *row[9:]) for row in rows]


def test_per_sample_filters_before_variant_selection_and_line_limit(tmp_path):
    rows = [
        (10, "PASS", "GT:FT", "0/1:LowGQ\t0/0:PASS"),
        (20, "PASS", "GT:FT", "1/1:LowDP\t0/1:PASS"),
        (30, ".", "GT:FT", "0/1:.\t0/0:PASS"),
        (40, "PASS", "GT:FT", "0/1:PASS\t1/1:LowDP"),
        (50, "q20", "GT:FT", "0/1:PASS\t1/1:PASS"),
        (60, "PASS", "GT:FT", "0/1:LowDP\t1/1:LowGQ"),
    ]
    agi, out = tmp_path / "calls.sqlite", tmp_path / "out.vcf"
    create_active_genome_index(_vcf(tmp_path / "calls.vcf", "A\tB", *rows), agi)
    expected = [(20, ".", "0/1:PASS"), (30, "0/1:.", "0/0:PASS"), (40, "0/1:PASS", ".")]
    result = export_variants(agi, out, max_records=1)
    assert (result["candidate_records"], result["exported_records"]) == (3, 1)
    assert _calls(out) == expected[:1]
    export_variants(agi, out)
    assert _calls(out) == expected
    export_variants(agi, out, variants_only=False)
    assert _calls(out) == [(10, ".", "0/0:PASS"), *expected]
    export_variants(agi, out, pass_only=False)
    assert _calls(out) == [(pos, *calls.split("\t")) for pos, _, _, calls in rows]


def test_pass_export_refreshes_cached_site_only_filter_results(tmp_path):
    source = _vcf(tmp_path / "calls.vcf", "A", (1, "PASS", "GT:FT", "0/1:q10"), (2, ".", "GT", "0/1"))
    agi, out = tmp_path / "calls.sqlite", tmp_path / "out.vcf"
    create_active_genome_index(source, agi)
    old = export_variants(agi, out, pass_only=False)
    manifest = Path(old["manifest_path"])
    data = json.loads(manifest.read_text())
    data["writer_version"] = "export-variants-v2-vcf-info-format"
    data["filters"]["pass_only"] = True
    manifest.write_text(json.dumps(data))
    result = export_variants(agi, out)
    assert (result["status"], result["candidate_records"], result["exported_records"]) == ("completed", 1, 1)
    assert _calls(out) == [(2, "0/1")]
    assert export_variants(agi, out)["status"] == "cached"


class PharmcatCallFilters(GenomiRuntimeTestCase):
    def test_failed_sample_at_passing_site_blocks_empty_matcher_input(self):
        root = Path(self._home_tmp.name)
        source = _vcf(root / "calls.vcf", "S", (1, "PASS", "GT:FT", "0/1:LowGQ"))
        call_operation("genomi.parse_source", {"source": str(source), "auto_reference_fasta": False})
        with patch("genomi.capabilities.pharmacogenomics.pharmcat.subprocess.run") as runner:
            result = call_operation("pharmacogenomics.run_pharmcat", {
                "mode": "pipeline", "pipeline_command": "synthetic_pipeline", "probe_version": False,
            })
        runner.assert_not_called()
        assert result["status"] == "no_pharmcat_vcf_records"
        assert result["pharmcat_input"]["candidate_records"] == 0
        assert result["input_preflight"]["scan_summary"]["non_pass_filter_records"] == 1

    def test_preflight_and_matcher_use_same_calls_after_intake_is_removed(self):
        root = Path(self._home_tmp.name)
        source = _vcf(
            root / "calls.vcf", "S",
            (1, "PASS", "GT:FT", "0/1:LowGQ;LowDP"),
            (2, ".", "GT", "0/1"),
            (3, "PASS", "GT:FT", "0/1:."),
            (4, "PASS", "GT:FT", "0/1"),
            (5, "q20", "GT:FT", "0/1:PASS"),
            (6, "pass", "GT", "1/1"),
            (7, "PASS", "GT:FT", "0/1:pass"),
            (8, "PASS", "GT:FT", "./.:PASS"),
            (9, "PASS", "GT:FT", "0/0:PASS"),
            (10, ".", "GT:FT", "0/0:LowDP"),
            (11, "PASS", "GT:FT", "0/1:PASS"),
        )
        call_operation("genomi.parse_source", {"source": str(source), "auto_reference_fasta": False})
        source.unlink()
        preflight = call_operation("pharmacogenomics.preflight_pharmcat")["input_preflight"]
        stats = preflight["scan_summary"]
        assert (stats["records_scanned"], stats["pass_records"], stats["non_pass_filter_records"]) == (11, 6, 5)
        assert preflight["filters_observed"] == {"PASS": 7, ".": 2, "q20": 1, "pass": 1}
        checks = {item["id"]: item for item in preflight["pharmcat_requirement_checks"]}
        assert checks["quality_filter_review"]["status"] == "review_filtered_records"

        def run(command, **kwargs):
            assert _calls(Path(command[1])) == [
                (2, "0/1"), (3, "0/1:."), (4, "0/1"), (8, "./.:PASS"), (9, "0/0:PASS"), (11, "0/1:PASS"),
            ]
            stage = Path(command[command.index("-o") + 1])
            (stage / "run.report.tsv").write_text("PharmCAT 3.2.0\nGene\tSource Diplotype\tPhenotype\tActivity Score\n")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch("genomi.capabilities.pharmacogenomics.pharmcat.subprocess.run", side_effect=run) as runner:
            result = call_operation("pharmacogenomics.run_pharmcat", {
                "mode": "pipeline", "pipeline_command": "synthetic_pipeline", "base_filename": "run",
                "output_dir": str(root / "result"), "probe_version": False,
            })
        runner.assert_called_once()
        assert result["status"] == "completed"
        assert result["pharmcat_input"]["exported_records"] == stats["pass_records"]
