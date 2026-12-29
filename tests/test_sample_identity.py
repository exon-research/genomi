"""Specimen identity checks on synthetic, local evidence only."""

import pytest

from genomi.active_genome_index.active_genome_index import (
    ActiveGenomeIndexNeed,
    create_active_genome_index,
    open_reader,
)
from genomi.active_genome_index.source_intake import parse_source
from genomi.active_genome_index.source_intake.sample_identity import (
    SampleEvidence,
    fingerprint_from_agi,
    validate_samples,
)


def _sample(label=None, role="variants", count=120):
    return SampleEvidence(label, role, {
        (str(i % 5 + 1), (i // 5 + 1) * 1_000_000): "AG" if i % 2 else "GG"
        for i in range(count)
    })


def test_concordance_reports_only_counts_and_tolerates_isolated_noise():
    left = _sample("specimen-one")
    right = _sample(role="array")
    right.fingerprint["1", 1_000_000] = "AA"
    assert validate_samples([left, right]) == {
        "sample_count": 2, "comparison_count": 1, "compared_site_count": 120,
        "discordant_site_count": 1, "confirmation_required_pair_count": 0,
    }


@pytest.mark.parametrize("confirmed", [False, True])
def test_conflicting_identifiers_rejected_even_for_matching_calls(confirmed):
    with pytest.raises(ValueError, match="^sample_id_mismatch$"):
        validate_samples([_sample("one"), _sample("two")], confirmed=confirmed)


def test_uninformative_primary_cannot_hide_supplementary_mismatch():
    left, right = _sample(), _sample()
    for key in list(right.fingerprint)[:10]:
        right.fingerprint[key] = "TT"
    with pytest.raises(ValueError, match="^sample_fingerprint_mismatch$"):
        validate_samples([SampleEvidence(None, "variants"), left, right], confirmed=True)


def test_invariant_positions_cannot_mask_disagreement():
    left, right = _sample(count=2000), _sample(count=2000)
    for i, key in enumerate(left.fingerprint):
        if i >= 120:
            left.fingerprint[key] = right.fingerprint[key] = "TT"
        elif i < 10:
            right.fingerprint[key] = "CC"
    with pytest.raises(ValueError, match="^sample_fingerprint_mismatch$"):
        validate_samples([left, right], confirmed=True)


@pytest.mark.parametrize("kind", ["few", "heterozygous", "homozygous", "clustered"])
def test_sparse_or_uninformative_pairs_require_confirmation(kind):
    sample = _sample(count=10 if kind == "few" else 120)
    if kind in {"heterozygous", "homozygous"}:
        value = "AC" if kind == "heterozygous" else "AA"
        sample = SampleEvidence(None, "variants", dict.fromkeys(sample.fingerprint, value))
    elif kind == "clustered":
        sample = SampleEvidence(None, "variants", {
            ("1", i): gt for i, gt in enumerate(sample.fingerprint.values(), 1)
        })
    pair = [sample, SampleEvidence(None, "array", sample.fingerprint)]
    with pytest.raises(ValueError, match="^sample_identity_confirmation_required$"):
        validate_samples(pair)
    assert validate_samples(pair, confirmed=True)["confirmation_required_pair_count"] == 1


@pytest.mark.parametrize("role", ["structural", "copy_number"])
def test_structural_evidence_requires_link_to_primary_and_confirmation(role):
    pair = [_sample("specimen-one"), SampleEvidence("specimen-one", role)]
    with pytest.raises(ValueError, match="^sample_identity_confirmation_required$"):
        validate_samples(pair)
    assert validate_samples(pair, confirmed=True)["compared_site_count"] == 0
    for placeholder in ["SAMPLE", "SAMPLE1", "unknown", None]:
        with pytest.raises(ValueError, match="^sample_identity_unverified$"):
            validate_samples([_sample(placeholder), SampleEvidence(placeholder, role)], confirmed=True)
    linked = [
        SampleEvidence(None, "variants", delivery_id="verified-one"),
        SampleEvidence(None, role, delivery_id="verified-one"),
    ]
    assert validate_samples(linked, confirmed=True)["confirmation_required_pair_count"] == 1
    linked.append(SampleEvidence(None, role, delivery_id="verified-two"))
    with pytest.raises(ValueError, match="^sample_identity_unverified$"):
        validate_samples(linked, confirmed=True)


def _reader(tmp_path, rows, build="GRCh38"):
    vcf = tmp_path / "synthetic.vcf"
    vcf.write_text(
        f"##fileformat=VCFv4.3\n##reference={build}\n##source=Sequencing.com\n"
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        + "".join(row.replace(" ", "\t") + "\n" for row in rows)
    )
    path = tmp_path / "index.sqlite"
    create_active_genome_index(vcf, path, genome_build=build)
    return open_reader(path, need=ActiveGenomeIndexNeed.REFERENCE)


def test_only_callable_autosomal_bases_enter_the_fingerprint(tmp_path):
    reader = _reader(tmp_path, [
        "chr1 10 . A G . PASS . GT:DP:GQ 1|0:30:60",
        "chr1 20 . A G . PASS . GT:DP:GQ 1/1:30:60",
        "chr1 30 . A G . PASS . GT:DP:GQ 1/1:9:60",
        "chr1 40 . A G . PASS . GT:DP:GQ 1/1:30:2",
        "chr1 50 . A G . PASS . GT:DP:GQ:FT 1/1:30:60:FAIL",
        "chr1 60 . A G . PASS . GT:DP:GQ 0/1:30:60",
        "chr1 60 . A G . PASS . GT:DP:GQ 1/1:30:60",
        "chr1 70 . TA T . PASS . GT:DP:GQ 1/1:30:60",
        "chr1 71 . A . . PASS END=75 GT:DP:GQ 0/0:30:60",
        "chr1 80 . A . . PASS END=89 GT:DP:GQ:MIN_DP 0/0:30:0:24",
        "chr1 90 . A . . PASS END=99 GT:DP:GQ:MIN_DP 0/0:30:0:8",
        "chrX 100 . A G . PASS . GT:DP:GQ 0/1:30:60",
    ])
    assert fingerprint_from_agi(reader) == {("1", 10): "AG", ("1", 20): "GG", ("1", 80): "AA"}


def test_variant_only_and_array_calls_match_by_coordinate_with_both_zygosities(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    sites = _sample().fingerprint
    vcf = _reader(tmp_path, [
        f"chr{chrom} {pos} . A G . PASS . GT:DP:GQ {'0/1' if bases == 'AG' else '1/1'}:30:60"
        for (chrom, pos), bases in sorted(sites.items())
    ], build="GRCh37")
    array = tmp_path / "synthetic.txt"
    array.write_text(
        "# This data file generated by 23andMe at: Mon Jan 01 00:00:00 2024\n"
        "# We are using reference human assembly build 37\n"
        "# rsid\tchromosome\tposition\tgenotype\n"
        + "".join(f"rs{i}\t{chrom}\t{pos}\t{bases[::-1]}\n" for i, ((chrom, pos), bases) in enumerate(sites.items()))
    )
    parsed = parse_source(array, genome_build="GRCh37")
    chip = open_reader(parsed["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE)
    pair = [
        SampleEvidence(None, "variants", fingerprint_from_agi(vcf)),
        SampleEvidence(None, "array", fingerprint_from_agi(chip)),
    ]
    assert validate_samples(pair)["compared_site_count"] == len(sites)
