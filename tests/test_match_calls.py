"""Follow exact ClinVar observations using only approved, retained VCF data."""

from csv import DictReader
import gzip
import json
from pathlib import Path

import pytest

from genomi import GenomeTables
from genomi.runtime.row_export import RowWriter
from genomi.tables import TableError
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin
from tests.test_multi_intake import vcf


def _replace_row(path, row):
    with path.open("wb") as stream:
        writer = RowWriter(stream)
        writer.write(row)
        return writer.receipt()


class TestMatchCalls(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        library.parent.mkdir(parents=True)
        with gzip.open(library, "wt") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##fileDate=20260312\n##source=ClinVar\n"
                "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            )
            for number in range(1, 28):
                handle.write(f"1\t100\t{number}\tA\tG\t.\t.\tCLNSIG=Benign\n")
            handle.write(
                "1\t201\t28\tACGT\tA\t.\t.\tCLNSIG=Benign\n"
                "1\t202\t29\tC\tT\t.\t.\tCLNSIG=Benign\n"
            )
        self.reads = []

    def parse(self, name="sample.vcf", *extra):
        path = self.genomi_home / name
        vcf(
            path,
            "chr1 100 . A G . LowQual . GT:AD 0/1:12,12",
            "chr1 100 . A G . PASS . GT:AD:FT:PS 0/1:10,20:PASS:.",
            "chr1 100 . A G . PASS . GT:AD:PS 0/1:17,13",
            "chr1 100 . A G . PASS . GT:AD 0/0:30,0",
            "chr1 201 . ACGT ATGT,A,AGGT . . . GT:AD:FT 1|2:0,12,14,0:.",
            *extra,
        )
        self.tool(
            "genomi.parse_source",
            source=str(path),
            genome_build="GRCh38",
            auto_reference_fasta=False,
            parallel_workers=1,
        )
        path.unlink()

    def host(self, name, params):
        if "sites" in params:
            with Path(params["sites"]).open() as stream:
                self.reads.append(
                    [(r["chrom"], r["pos"]) for r in DictReader(stream, delimiter="\t")]
                )
        else:
            self.match_export = Path(params["output"])
        return self.tool(name, **params)

    def test_one_row_per_match_across_pages_and_same_locus_conflicts(self):
        self.parse()
        for call in (None, self.host):
            with GenomeTables(call, workspace=self.genomi_home) as genome:
                matches = genome.query_matches()
                assert matches.result["page"]["remaining"] > 0
                rows = list(genome.match_calls(matches, fields=["AD", "FT", "PS"]))
                assert len(rows) == len(matches) == 55
                for row, match in zip(rows, matches, strict=True):
                    assert row["match_number"] == match["match_number"]
                    assert row["clinvar_id"] == match["clinvar"]["clinvar_id"]
                    assert row["agi_snapshot_id"] == matches.result["agi_snapshot_id"]
                    assert row["record_offset"] == match["sample_call"]["record_offset"]
                    assert all(
                        v is None or isinstance(v, (str, int)) for v in row.values()
                    )
                repeated = [r for r in rows if r["pos"] == 100]
                assert {r["locus_issue"] for r in repeated} == {"conflicting_genotypes"}
                assert len({r["record_offset"] for r in repeated}) == 2
                assert {
                    (r["format_AD"], r["format_FT"], r["format_PS"]) for r in repeated
                } == {("10,20", "PASS", "."), ("17,13", None, "")}
                assert {(r["gt"], r["filter"]) for r in repeated} == {("0/1", "PASS")}
                empty = genome.query_matches(variation_ids=["900"])
                assert list(genome.match_calls(empty)) == []
        assert self.reads == [[("chr1", "100"), ("chr1", "201")]]

    def test_pandas_preserves_multiallelic_order_and_native_trimmed_anchor(self):
        pd = pytest.importorskip("pandas")
        self.parse("source.g.vcf", "chr1 230 . A <NON_REF> . PASS END=300 GT:DP 0/0:36")
        with GenomeTables(self.host, workspace=self.genomi_home) as genome:
            table = genome.query_matches(
                variation_ids=["28", "29"], include_trimmed_sample_alleles=True
            )
            frame = pd.DataFrame.from_records(
                genome.match_calls(table, fields=["AD", "FT", "PS"])
            )
            assert list(frame.match_number) == [row["match_number"] for row in table]
            assert frame.record_offset.nunique() == 1
            assert frame.set_index("clinvar_id").alt.to_dict() == {
                "28": "A",
                "29": "ATGT",
            }
            assert (
                frame.set_index("clinvar_id").loc["29", "match_basis"]
                == "trimmed_sample_allele"
            )
            assert list(frame.pos) == [201, 201]
            assert list(frame.record_alt) == ["ATGT,A,AGGT"] * 2
            assert list(frame["gt"]) == ["1|2", "1|2"]
            assert list(frame["filter"]) == [".", "."]
            assert list(frame.format_AD) == ["0,12,14,0"] * 2
            assert list(frame.format_FT) == [".", "."]
            assert frame.format_PS.isna().all()
        assert self.reads == [[("chr1", "201")]]

    def test_native_carried_alt_keeps_placeholder_slots_and_ignores_partial_calls(self):
        self.parse(
            "sample.g.vcf",
            "chr1 202 . C G,T,<NON_REF> . PASS . GT:AD:FT 0/2:10,0,7,0:PASS",
            "chr1 202 . C G,T,<NON_REF> . PASS . GT:AD:FT ./2:1,0,3,0:.",
            "chr1 202 . C G,T,<NON_REF> . PASS . GT:AD:FT 2/2:0,0,8,0:LowDP",
            "chr1 230 . A <NON_REF> . PASS END=300 GT:DP 0/0:36",
        )

        def changed_alt(name, params):
            result = self.host(name, params)
            if "sites" not in params:
                path = Path(params["output"])
                row = json.loads(path.read_bytes())
                row["sample_call"]["alt"] = "G"
                result["match_records_export"] = _replace_row(path, row)
            return result

        with GenomeTables(workspace=self.genomi_home) as genome:
            matches = genome.query_matches(variation_ids=["29"])
            (row,) = genome.match_calls(matches, fields=["AD", "FT"])
            assert (row["alt"], row["record_alt"], row["gt"]) == ("T", "G,T,<NON_REF>", "0/2")
            assert (row["format_AD"], row["format_FT"]) == ("10,0,7,0", "PASS")
            (site,) = genome.join_sites([row], genome_build="GRCh38")
            partial = next(r for r in site["records"] if r["genotype"] == "./2")
            assert partial["allele_counts"] is None

        with GenomeTables(changed_alt, workspace=self.genomi_home) as genome:
            matches = genome.query_matches(variation_ids=["29"])
            with pytest.raises(TableError, match="disagrees"):
                list(genome.match_calls(matches))

    def test_fields_export_identity_and_context_are_checked_before_follow_up(self):
        self.parse()
        with GenomeTables(self.host, workspace=self.genomi_home) as genome:
            table = genome.query_matches(variation_ids=["9"])
            for fields in ("AD", ["AD", "AD"], ["DP:FT"], [None]):
                with pytest.raises(ValueError, match="FORMAT"):
                    genome.match_calls(table, fields=fields)
            with pytest.raises(ValueError, match="query_matches"):
                genome.match_calls(list(table))
            with GenomeTables(self.host, workspace=self.genomi_home) as other:
                with pytest.raises(ValueError, match="query_matches"):
                    other.match_calls(table)
            table.result["agi_snapshot_id"] = "unrelated"
            with pytest.raises(TableError, match="snapshot"):
                list(genome.match_calls(table))
        with genome, pytest.raises(ValueError, match="query_matches"):
            genome.match_calls(table)
        assert self.reads == []

    def test_follow_up_rechecks_approval(self):
        self.parse()

        def host(name, params):
            return self.tool(name, error="sites" in params, **params)

        with GenomeTables(host, workspace=self.genomi_home) as genome:
            table = genome.query_matches(variation_ids=["28"])
            agi_id = table.result["evidence_envelope"]["query_scope"]["agi_id"]
            self.tool("active_genome_index.revoke_access", agi_id=agi_id)
            with pytest.raises(
                TableError, match="active_genome_index_approval_required"
            ):
                list(genome.match_calls(table))

    def test_a_closed_block_cannot_truncate_a_paused_selection_silently(self):
        self.parse()
        with GenomeTables(self.host, workspace=self.genomi_home) as genome:
            table = genome.query_matches(variation_ids=["1"])
            exported = iter(table)
            assert next(exported)["clinvar"]["clinvar_id"] == "1"
            paused = genome.match_calls(table)
            unopened = genome.match_calls(table)
            assert next(paused)["clinvar_id"] == "1"
        self.parse("new.vcf", "chr1 400 . A G . PASS . GT 0/1")
        with genome:
            current = genome.query_matches(variation_ids=["1"])
            assert current.result["agi_snapshot_id"] != table.result["agi_snapshot_id"]
            for rows in (paused, unopened, exported):
                with pytest.raises(RuntimeError, match="original GenomeTables block"):
                    next(rows)
        assert len(self.reads) == 1

    def test_callback_keeps_original_approved_selection_after_profile_switch(self):
        self.parse()
        with GenomeTables(self.host, workspace=self.genomi_home) as genome:
            matches = genome.query_matches(variation_ids=["28"])
            self.parse("other.vcf", "chr1 400 . A G . PASS . GT 0/1")
            current = self.tool("active_genome_index.query_records", regions=["1:201"])
            (row,) = genome.match_calls(matches, fields=["AD"])
            assert current["agi_snapshot_id"] != row["agi_snapshot_id"]
            assert row["agi_snapshot_id"] == matches.result["agi_snapshot_id"]
            assert row["format_AD"] == "0,12,14,0"

    def test_missing_sample_offsets_wrong_source_and_changed_match_export_are_refused(
        self,
    ):
        self.parse()

        def altered(name, params):
            result = self.host(name, params)
            path = Path(params["output"])
            row = json.loads(path.read_bytes())
            if issue == "source":
                row["source_format"] = "array"
            else:
                row["sample_call"]["record_offset"] = issue
            result["match_records_export"] = _replace_row(path, row)
            return result

        with GenomeTables(altered, workspace=self.genomi_home) as genome:
            for issue in ("source", None, True, -1, "177"):
                matches = genome.query_matches(variation_ids=["28"])
                with (
                    self.subTest(issue=issue),
                    pytest.raises(ValueError, match="VCF|record_offset"),
                ):
                    list(genome.match_calls(matches))
        with GenomeTables(self.host, workspace=self.genomi_home) as genome:
            for ids in (["28"], ["900"]):
                matches = genome.query_matches(variation_ids=ids)
                self.match_export.write_bytes(b"{}\n")
                with pytest.raises(TableError, match="changed"):
                    list(genome.match_calls(matches))
        assert self.reads == []

    def test_wrong_snapshot_missing_duplicate_and_mismatched_observations_fail_closed(
        self,
    ):
        self.parse()

        def altered(name, params):
            result = self.host(name, params)
            if "sites" not in params:
                return result
            if problem == "snapshot":
                result["agi_snapshot_id"] = "unrelated"
                return result
            path = Path(params["output"])
            group = json.loads(path.read_bytes())
            (record,) = group["records"]
            if problem == "missing":
                record["record_offset"] += 1
            elif problem == "duplicate":
                group["records"].append(record)
            else:
                record["ref"] = "T"
            result["joined_sites_export"] = _replace_row(path, group)
            return result

        with GenomeTables(altered, workspace=self.genomi_home) as genome:
            table = genome.query_matches(variation_ids=["28"])
            for problem in ("snapshot", "missing", "duplicate", "wrong_ref"):
                with self.subTest(problem=problem), pytest.raises(TableError):
                    list(genome.match_calls(table))
