"""Behavioral checks for the development-only BGZF experiment."""

import pysam
import pytest

from genomi.active_genome_index import read_scope
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi
from genomi.runtime import context
from scripts.audit.packed_vcf import Pin


@pytest.fixture
def register(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_SESSION_ID", "audit-session")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")

    def build(rows, workers=1, provider=""):
        path = tmp_path / "sample.g.vcf"
        path.write_text(
            "##fileformat=VCFv4.5\n"
            f"{provider}"
            "##reference=GRCh38\n"
            "##contig=<ID=chr1,length=248956422>\n"
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(row.replace(" ", "\t") + "\n" for row in rows)
        )
        source = tmp_path / "sample.g.vcf.gz"
        pysam.tabix_compress(str(path), str(source))
        call_operation("genomi.parse_source", dict(source=str(source), genome_build="GRCh38", parallel_workers=workers))
        reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="storage audit")
        assert reader.complete
        return source, reader

    return build


def test_compact_windows_preserve_provider_reference_quality(register, tmp_path):
    source, agi = register(
        ["chr1 20 . G <NON_REF> . PASS END=25 GT:DP:GQ:MIN_DP 0/0:30:0:16"],
        provider="##source=Sequencing.com\n",
    )
    intervals = [("1", 21, 22)]
    expected = agi.query_regions(intervals)
    assert expected[0][0]["reference_quality_basis"] == "sequencingdotcom_pass_min_dp"
    with Pin.create(source, tmp_path / "compact").open() as reader:
        assert reader.query_regions(intervals) == expected
        assert reader.classify_site_calls([("1", 21)]) == agi.classify_site_calls([("1", 21)])


def test_compact_spans_filters_and_paging_after_source_removal(register, tmp_path):
    source, agi = register([
        "chr1 10 . A <*> . PASS END=18 GT:DP:GQ:LEN 0/0:30:90:4",
        "chr1 20 . G <NON_REF> . PASS . GT:DP:GQ:LEN 0/0:30:90:2",
        "chr1 30 rs30 G <DEL> . PASS END=39 GT:DP:GQ 0/0:30:90",
        "chr1 50 rs50;rs51 T G . PASS . GT:DP:GQ:FT 0/1:30:90:q10",
        "chr1 50 rs51;rs52 T G,C . PASS . GT:DP:GQ:FT 2|1:30:90:PASS",
        "chr1 60 . C <NON_REF> . PASS END=64 GT:DP:GQ 0/0:32:93",
        "chr1 65 . T <NON_REF> . PASS END=69 GT:DP:GQ 0/0:32:93",
        "chr1 80 rs80 C A . PASS NOTE=" + "Ω" * 40000 + " GT:DP:GQ 0|1:32:93",
        "chr1 90 . G <DEL> . PASS END=100000 GT:DP:GQ 0/1:35:80",
        *(f"chr1 {p} rs{p} A G . PASS . GT:DP:GQ 0/1:35:80" for p in range(1000, 2400)),
    ])
    pin = Pin.create(source, tmp_path / "compact")
    assert pin.hashes == Pin.create(source, tmp_path / "full", layout="eager").hashes
    assert pin.hashes == Pin.create(source, tmp_path / "projected", layout="registered").hashes
    source.unlink()
    sites = [("1", p) for p in (13, 14, 21, 35, 50, 65, 80, 2310, 100000, 100001)]
    windows = [(c, p, p) for c, p in sites]
    with pin.open() as reader:
        records = reader.query_regions(windows)
        assert records == agi.query_regions(windows)
        assert [[r["pos"] for r in group] for group in records] == [
            [10], [], [20], [], [50, 50], [60], [80], [90, 2310], [90], [],
        ]
        assert records[5][0]["info_raw"] == "END=69"
        assert reader.query_regions(windows[::-1], limit=1) == agi.query_regions(windows[::-1], limit=1)
        assert reader.classify_site_calls(sites) == agi.classify_site_calls(sites)
        panel = [dict(chrom="1", pos=p, effect_allele="G", other_allele="A",
                      reference_allele="A", effect_weight=1, variant_index=i) for i, p in enumerate((14, 2310))]
        assert reader.dosage_for_variants(panel) == agi.dosage_for_variants(panel)
        names = ["rs51", "rs51;rs52", "rs51", ("1", 50)]
        assert reader.query_anchors(names, limit=1, pass_only=True)[0][0]["genotype"] == "2|1"
        assert reader.query_anchors(names) == agi.query_anchors(names)
        assert reader.query_anchors(["rs51"])[0][0]["genotype"] == "0/1"


def test_refuse_reference_grouping_drift(register, tmp_path):
    # In the deferred pass an intervening variant can be absent during merging.
    source, agi = register([
        "chr1 1 . A <NON_REF> . PASS END=10 GT:DP:GQ 0/0:32:93",
        "chr1 4 rs4 G A . PASS . GT:DP:GQ 0/1:20:60",
        "chr1 11 . G <NON_REF> . PASS END=20 GT:DP:GQ 0/0:32:93",
    ])
    root = tmp_path / "compact"
    observed = agi.query_region("1", 1, 20)
    with Pin.create(source, tmp_path / "projected", layout="registered").open() as reader:
        assert reader.query_regions([("1", 1, 20)]) == [observed]
    if observed[0]["end"] == 10:
        # A future single-pass equivalent build can be represented exactly.
        with Pin.create(source, root).open() as reader:
            assert reader.query_regions([("1", 1, 20)]) == [observed]
    else:
        with pytest.raises(ValueError, match="mismatch"):
            Pin.create(source, root)
        assert not root.exists()


def test_projection_preserves_reference_pages_across_worker_boundaries(register, tmp_path):
    from genomi.active_genome_index.reference_coverage import reference_segments

    source, agi = register([
        f"chr1 {p} . A <NON_REF> . PASS END={p} GT:DP:GQ 0/0:20:60" for p in range(1, 6001)
    ], workers=3)
    pin = Pin.create(source, tmp_path / "projected", layout="registered")
    source.unlink()
    with pin.open() as reader:
        expected = agi.query_region("1", 1, 6000, limit=6000)
        assert reader.query_regions([("1", 1, 6000)], limit=6000) == [expected]
        for limit in (1, 2, len(expected)):
            baseline = agi.coverage("1", 1, 6000, limit=limit)
            page = reader.query_regions([("1", 1, 6000)], limit=limit + 1)[0]
            assert page[:limit] == baseline["records"]
            if len(page) > limit:
                assert baseline["truncated"] and baseline["covered_bases"] is None
            else:
                segments, _ = reference_segments(page, 1, 6000)
                assert sum(b - a + 1 for a, b in segments) == baseline["covered_bases"] == 6000


@pytest.mark.parametrize("component", [0, 1])
def test_cached_panel_stays_bound_to_grant_and_files(register, tmp_path, monkeypatch, component):
    source, agi = register(["chr1 10 rs1 A G . PASS . GT:DP:GQ 0/1:40:99"])
    pin = Pin.create(source, tmp_path / "compact")
    with pin.open() as reader:
        assert reader.query_anchors(["rs1"]) == agi.query_anchors(["rs1"])
        context.revoke_agi_access()
        with pytest.raises(PermissionError):
            reader.query_anchors(["rs1"])
        context.approve_agi_access(agi_id=pin.grant.agi_id)
        with monkeypatch.context() as other:
            other.setenv("GENOMI_SESSION_ID", "different-session")
            context.approve_agi_access(agi_id=pin.grant.agi_id)
            with pytest.raises(PermissionError):
                reader.query_anchors(["rs1"])
        with read_scope.single_snapshot_batch():
            assert reader.query_anchors(["rs1"]) == agi.query_anchors(["rs1"])
            with pytest.raises(read_scope.SnapshotChanged):
                read_scope.bind_snapshot("different")
        with read_scope.single_snapshot_batch():
            read_scope.bind_snapshot("different")
            with pytest.raises(read_scope.SnapshotChanged):
                reader.query_anchors(["rs1"])
    with pytest.raises(ValueError, match="Closed"):
        reader.query_anchors(["rs1"])
    path = pin.files[component]
    with pytest.raises(ValueError, match="Changed"):
        with pin.open() as warm:
            warm.query_anchors(["rs1"])
            path.chmod(0o600)
            with path.open("r+b") as f:
                f.write(b"!")
            with pytest.raises(ValueError, match="Changed"):
                warm.query_anchors(["rs1"])
    with pytest.raises(ValueError, match="Changed"), pin.open():
        pytest.fail("Changed file was accepted")


def test_compact_reader_keeps_declared_spans_and_assembly(register, tmp_path):
    source, agi = register([
        "chr1 248956422 . AA GA . PASS . GT:DP:GQ 0/1:20:50",
        "chrM 16570 . A G . PASS . GT:DP:GQ 1:20:50",
    ])
    sites = [("1", 248956422), ("MT", 16570)]
    with Pin.create(source, tmp_path / "compact").open() as reader:
        calls = reader.classify_site_calls(sites)
        assert calls == agi.classify_site_calls(sites)
        assert [c["reason"] for c in calls] == ["outside_declared_contig", "outside_assembly_contig"]
        panel = [dict(chrom="MT", pos=16570, effect_allele="G", other_allele="A",
                      reference_allele="A", effect_weight=1, variant_index=1)]
        assert reader.dosage_for_variants(panel) == agi.dosage_for_variants(panel)


def test_compact_reader_includes_secondary_anchors_independently_of_prior_queries(register, tmp_path):
    source, agi = register([
        "chr1 9 . AA GG . PASS . GT:DP:GQ 1:23:60",
        "chr1 10 . A G . PASS . GT:DP:GQ 0:23:60",
    ])
    pin = Pin.create(source, tmp_path / "compact")
    v = dict(chrom="1", pos=9, effect_allele="GG", other_allele="AA", effect_weight=1, variant_index=1)
    for ref in ("AA", None):
        panel = [dict(v, reference_allele=ref), dict(v, pos=2**63)]
        with pin.open() as reader:
            expected = agi.dosage_for_variants(panel)
            assert expected[0]["reason"] == "conflicting_genotype_calls"
            assert reader.dosage_for_variants(panel) == expected
            sites = [("1", 9), ("1", 10), ("1", 2**63)]
            assert reader.classify_site_calls(sites) == agi.classify_site_calls(sites)
            assert reader.dosage_for_variants(panel) == expected
        with pin.open() as reader:
            assert reader.classify_site_calls([("1", 9)]) == agi.classify_site_calls([("1", 9)])


def test_compact_reader_keeps_representable_anchor_for_overflowing_end(register, tmp_path):
    source, agi = register(["chrUn_Y 2147483647 . A G . PASS . GT:DP:GQ 1:23:60"])
    pin = Pin.create(source, tmp_path / "compact")
    term = dict(chrom="chrUn_Y", pos=2147483647, effect_allele="GG", other_allele="AA",
                reference_allele="AA", effect_weight=1, variant_index=1)
    expected = agi.dosage_for_variants([term])
    assert expected[0]["reason"] == "invalid_coordinate"
    with pin.open() as reader:
        assert reader.dosage_for_variants([term]) == expected
        reader.classify_site_calls([("chrUn_Y", 2147483647)])
        assert reader.dosage_for_variants([term]) == expected
