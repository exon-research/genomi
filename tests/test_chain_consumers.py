"""A plausible point match must not survive an inconsistent assembly map."""

import gzip

import pytest

from genomi import LocalChainPair
from genomi.capabilities.prs.harmonize import lift_score_variants
from genomi.capabilities.rare_variants.assessability import _map_alleles
from genomi.clinvar_match_model import ClinVarLifters, lift_probe
from genomi.runtime.liftover import (
    LiftoverConfigurationError,
    chain_file_path,
    get_liftover,
)

FORWARD = "chain 9 1 100 + 0 5 1 100 + 10 15 1\n5\n\n"
REVERSE = "chain 9 1 100 + 10 15 1 100 + 0 5 1\n5\n\n"
SITE = ("1", 1, "A", "T")


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path))
    old = chain_file_path("37", "38")
    new = chain_file_path("38", "37")
    old.parent.mkdir(parents=True)
    old.write_bytes(gzip.compress(FORWARD.encode()))
    new.write_bytes(gzip.compress(REVERSE.encode()))
    try:
        yield old, new
    finally:
        get_liftover.cache_clear()


def translated():
    return lift_score_variants(
        [{"chrom": "1", "pos": 1, "effect_allele": "A", "other_allele": "T"}],
        source_build="37",
        target_build="38",
    )


def check_rejected(files):
    old, _ = files
    with pytest.raises(LiftoverConfigurationError):
        LocalChainPair(old.parent, "37", "38")
    with pytest.raises(LiftoverConfigurationError):
        ClinVarLifters.for_builds("37", "38")
    assert _map_alleles({SITE}, "37", "38", array=False) == {}


def test_consistent_bare_names_and_build_direction(files):
    old, _ = files
    pair = LocalChainPair(old.parent, "37", "38")
    for chrom in ("1", "chr1"):
        assert pair.map_position(chrom, 1) == (chrom, 11, "+")
        assert get_liftover("37", "38").lift_position(chrom, 1) == (chrom, 11)
    mapper = ClinVarLifters.for_builds("37", "38")
    assert lift_probe(mapper, *SITE) == ("1", 11, "+", "A", "T")
    assert _map_alleles({SITE}, "37", "38", array=False) == {SITE: ("1", 11, "A", "T")}
    assert translated()["lifted"][0]["pos"] == 11
    with pytest.raises(LiftoverConfigurationError):
        ClinVarLifters(mapper.forward, mapper.forward)


def test_round_trip_in_opposite_assemblies(files):
    old, new = files
    old.write_bytes(
        gzip.compress(b"chain 9 chr1 248956422 + 0 5 chr1 249250621 + 10 15 1\n5\n")
    )
    new.write_bytes(
        gzip.compress(b"chain 9 chr1 249250621 + 10 15 chr1 248956422 + 0 5 1\n5\n")
    )
    check_rejected(files)
    with pytest.raises(LiftoverConfigurationError, match="contradicts"):
        translated()


@pytest.mark.parametrize("conflict", ["source", "target"])
def test_shared_map_aliases_and_inconsistent_reciprocal_lengths(files, conflict):
    old, new = files
    assert translated()["lifted"][0]["pos"] == 11
    new.write_bytes(gzip.compress(REVERSE.replace("100", "101", 1).encode()))
    check_rejected(files)
    new.write_bytes(gzip.compress(REVERSE.encode()))
    a, b = ("chr1", "1") if conflict == "source" else ("1", "chr1")
    extra = f"chain 5 {a} 100 + 0 5 {b} 100 + 20 25 2\n5\n"
    old.write_bytes(gzip.compress((FORWARD + extra).encode()))
    check_rejected(files)
    with pytest.raises(LiftoverConfigurationError, match="aliases"):
        translated()


@pytest.mark.parametrize("damage", ["end", "checksum", "stream"])
def test_broken_gzip_is_a_configuration_failure(files, damage):
    old, _ = files
    data = bytearray(old.read_bytes())
    if damage == "end":
        del data[-3:]
    elif damage == "checksum":
        data[-8] ^= 1
    else:
        data[10] = 0xFF
    old.write_bytes(data)
    check_rejected(files)
    with pytest.raises(LiftoverConfigurationError):
        translated()
