"""Synthetic read-review identity checks."""

from collections import Counter

import pytest

from genomi.active_genome_index.read_controls import controls, verify
from genomi.active_genome_index.source_intake import parse_source
from tests.test_multi_intake import group, opened, vcf


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "read-controls")
    monkeypatch.chdir(tmp_path)


def test_panel_uses_only_unmasked_diploid_nonreference_snps_away_from_targets():
    calls = vcf(
        "calls.vcf",
        "chr1 100 . A G 90 PASS . GT:DP:GQ 1|0:30:80",
        "chr1 200 . A G,<NON_REF> 90 PASS . GT:DP:GQ 1/1:30:80",
        "chr1 300 . A G 90 PASS . GT:DP:GQ 1/1:30:80",
        "chr1 350 . A G 90 PASS . GT:DP:GQ 1/1:30:80",
        "chr1 400 . A G 90 PASS . GT:DP:GQ 0/1:30:80",
        "chr1 500 . A G 90 PASS . GT:DP:GQ 1/1:30:0",
        "chr1 600 . A G 90 PASS . GT:DP 1/1:30",
        "chr1 700 . A G 90 PASS . GT:DP:GQ 1/1:3:80",
        "chr1 800 . A G 90 PASS . GT:DP:GQ 1/.:30:80",
        "chr1 900 . A G 90 PASS . GT:DP:GQ 1:30:80",
        "chr1 1000 . A G,T 90 PASS . GT:DP:GQ 1/2:30:80",
        "chr1 1100 . A . . PASS END=1110 GT:DP:GQ:MIN_DP 0/0:30:0:30",
        "chr1 1200 . A G 90 LowQual . GT:DP:GQ 1/1:30:80",
        "chr1 1300 . A G 90 PASS . GT:DP:GQ:FT 1/1:30:80:LowQual",
        "chr1 1500 . A G 90 PASS . GT:DP:GQ 0/1:30:80",
        "chr1 1521 . A C 90 PASS . GT:DP:GQ 0/1:30:80",
        "chrX 1400 . A G 90 PASS . GT:DP:GQ 1/1:30:80",
    )
    event = vcf("event.vcf", "1 399 sv A <DEL> . PASS END=420;SVTYPE=DEL GT 0/1")
    reader = opened(parse_source(group(calls, event)))
    assert controls(reader, {("chr1", 300)}) == {("1", 100): "AG", ("1", 200): "GG"}


def _reads(panel):
    return {site: Counter(gt * 12) for site, gt in panel.items()}


def test_dispersed_reproducible_panel_and_partial_read_coverage():
    # Keep all 100 sites on the shorter autosomes as well.
    calls = vcf("calls.vcf", *(
        f"{chrom} {i * 400000} . A G 90 PASS . GT:DP:GQ {i % 2}/1:30:80"
        for chrom in range(1, 23) for i in range(1, 101)
    ))
    reader = opened(parse_source(calls["path"]))
    panel = controls(reader, set())
    assert panel == controls(reader, set())
    assert Counter(panel.values()) == {"GG": 1000, "AG": 1000}
    assert len({chrom for chrom, _ in panel}) == 22
    reads = _reads(panel)
    sites = list(panel)
    del reads[sites[0]]
    reads[sites[1]] = Counter(A=11)
    reads[sites[2]] = Counter(A=18, G=4)
    stats = verify(panel, reads)
    assert stats["compared_site_count"] == 1997
    assert stats["insufficient_depth_site_count"] == 2
    assert stats["ambiguous_site_count"] == 1
    assert stats["discordant_site_count"] == 0
    assert all(type(n) is int for n in stats.values())


def _panel():
    return {(str(i % 3 + 1), i * 1_000_000): "AG" if i % 2 else "GG" for i in range(1, 101)}


def test_sample_identity_uses_independent_calls_and_strict_discordance_limit():
    panel = _panel()
    reads = _reads(panel)
    for site in list(panel)[:2]:
        reads[site] = Counter(A=30)
    assert verify(panel, reads)["discordant_site_count"] == 2
    reads[list(panel)[2]] = Counter(A=30)
    with pytest.raises(ValueError, match="^sample_fingerprint_mismatch$"):
        verify(panel, reads)


@pytest.mark.parametrize("mixed", [Counter(A=4, G=20), Counter(A=1, G=23), Counter(A=10, C=4, G=10)])
def test_mixtures_do_not_disappear_through_call_filtering(mixed):
    panel = _panel()
    reads = _reads(panel)
    reads.update({site: mixed for site, gt in panel.items() if gt == "GG"})
    with pytest.raises(ValueError, match="^mixed_read_controls$"):
        verify(panel, reads)


@pytest.mark.parametrize("bad", [Counter(A=-1), Counter(N=25), Counter(A=10.5)])
def test_invalid_counts_block_comparison(bad):
    panel = _panel()
    with pytest.raises(ValueError, match="^invalid_read_control_counts$"):
        verify(panel, {next(iter(panel)): bad})


def test_sparse_low_depth_localized_or_single_class_evidence_cannot_verify_identity():
    panel = _panel()
    for reads in ({}, {site: Counter(gt * 5) for site, gt in panel.items()}, dict(list(_reads(panel).items())[1:])):
        with pytest.raises(ValueError, match="^insufficient_read_controls$"):
            verify(panel, reads)
    for limited in (
        {("1", pos): gt for (_, pos), gt in panel.items()},
        {(chrom, pos // 100000): gt for (chrom, pos), gt in panel.items()},
        dict.fromkeys(panel, "GG"),
        dict.fromkeys(panel, "AG"),
    ):
        with pytest.raises(ValueError, match="^insufficient_read_controls$"):
            verify(limited, _reads(limited))


def test_high_mate_disagreement_cannot_be_discarded_before_verification():
    panel = _panel()
    with pytest.raises(ValueError, match="^mixed_read_controls$"):
        verify(panel, _reads(panel), Counter({site: 108 for site in panel}))


def test_out_of_range_sites_cannot_become_controls():
    calls = vcf(
        "calls.vcf",
        "chr22 105000 . A G 90 PASS . GT:DP:GQ 0/1:30:80",
        "chr22 95000000 . A G 90 PASS . GT:DP:GQ 1/1:30:80",
    )
    reader = opened(parse_source(calls["path"]))
    assert controls(reader, set()) == {("22", 105000): "AG"}
