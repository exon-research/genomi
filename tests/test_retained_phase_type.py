"""Projection must honor retained FORMAT declarations without reopening the input."""

import json

import pysam
import pytest

from genomi import Callsets, GenomeTables, GenotypePanel, project_haplotypes
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_phase_set_types import LINKED, NUMBER, SEPARATE, TEXT, evaluate, fixture


class RetainedPhaseSets(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def verify_projection(self, text, pairs, *, label=None, reason=None):
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        source = self.genomi_home / "contig.vcf"
        source.write_text(text)
        self.tool(
            "genomi.parse_source", source=str(source), genome_build="GRCh38", auto_reference_fasta=False,
        )
        source.unlink()
        batch = self.tool("active_genome_index.query_records", regions=["12:4-6"])
        with GenomeTables(workspace=self.genomi_home) as genome:
            sites = [{"chrom": "12", "pos": 4, "end": 6}]
            joined = list(genome.join_sites(sites, genome_build="GRCh38"))
        for group in [batch["regions"][0], joined[0]]:
            self.assertEqual([r.get("phase_set_type") for r in group["records"]], [label, label])
            projection = project_haplotypes(json.loads(json.dumps(group)), "AGC")
            self.assertEqual(projection.pairs, pairs)
            self.assertEqual(projection.reason, reason)

    def test_literal_labels_preserved(self):
        self.verify_projection(fixture(), SEPARATE, label="String")

    def test_redacted_phase_identifiers_cannot_link_records(self):
        self.genomi_home.mkdir(parents=True, exist_ok=True)
        source = self.genomi_home / "redacted.vcf"
        for tag, first, second, prefix in [
            ("PS", "/one/phase", "/two/phase", ""),
            ("PSL", "a,/one/phase", "b,/two/phase", "a,"),
        ]:
            text = fixture(first, second)
            if tag == "PSL":
                text = text.replace("ID=PS,Number=1", "ID=PSL,Number=.").replace("GT:PS", "GT:PSL")
            source.write_text(text)
            self.tool("genomi.parse_source", source=str(source), genome_build="GRCh38", auto_reference_fasta=False)
            source.unlink()
            group = self.tool("active_genome_index.query_records", regions=["12:4-6"])["regions"][0]
            self.assertEqual(group["records"][0]["sample"][tag], prefix + "[omitted_local_path]")
            self.assertEqual(project_haplotypes(group, "AGC").reason, "unsupported_phase")

    def test_numeric_labels_follow_type(self):
        self.verify_projection(fixture("007", "7"), tuple(sorted(LINKED + SEPARATE)), label="String")

    def test_ordinary_numbers_unchanged(self):
        self.verify_projection(fixture("007", "7", declaration=NUMBER), SEPARATE)

    def test_non_scalar_declaration(self):
        self.verify_projection(
            fixture("007", "7", declaration=TEXT.replace("Number=1", "Number=.")),
            (), label="unsupported", reason="unsupported_phase",
        )


@pytest.mark.parametrize("header", [
    TEXT + "\n" + NUMBER,
    NUMBER + "\n" + NUMBER,
    TEXT.replace("Number=1", "Number=2"),
    TEXT.replace("String", "Float"),
    TEXT.rstrip(">"),
])
def test_explicit_incompatible_ps_cannot_link_numeric_tokens(header, tmp_path):
    text = fixture("007", "7", declaration=header)
    assert evaluate(text).reason == "unsupported_phase"
    source = tmp_path / "calls.vcf"
    source.write_text(text)
    path = pysam.tabix_index(str(source), preset="vcf")
    with Callsets({"a": path}, genome_build="GRCh38") as calls:
        group = calls.query("12", 4, 6)["a"]
    assert project_haplotypes(group, "AGC").reason == "unsupported_phase"
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        matrix = panel.phase_blocks("12")
    assert matrix.block[:, 0].tolist() == [matrix.UNSUPPORTED] * 2
