"""Public cross-assembly API, checked from chain bytes through sample matrices."""

from contextlib import ExitStack
import gc
import gzip
import hashlib
import weakref

import numpy as np
import pytest

from genomi import GenotypePanel, LocalChainPair
from genomi.runtime import liftover
from genomi.runtime.liftover import CHAIN_FILES
from genomi.runtime.primary_sequences import PRIMARY
from tests.test_allele_intersection import write
from tests.test_callsets import indexed


def chains(tmp_path):
    texts = [
        "chain 11 chr1 100 + 0 5 chr1 100 + 10 15 1\n2 1 1\n2\n\n"
        "chain 8 chr1 100 + 5 8 chr1 100 - 20 23 2\n3\n\n"
        "chain 1 chr1 100 + 8 9 chr2 100 + 40 41 3\n1\n",
        "chain 11 chr1 100 + 10 15 chr1 100 + 0 5 1\n2 1 1\n2\n\n"
        "chain 8 chr1 100 + 77 80 chr1 100 - 92 95 2\n3\n\n"
        "chain 1 chr2 100 + 40 41 chr1 100 + 8 9 3\n1\n",
    ]
    digests = []
    for text, pair in zip(
        texts, [("GRCh37", "GRCh38"), ("GRCh38", "GRCh37")], strict=True
    ):
        data = gzip.compress(text.encode())
        (tmp_path / CHAIN_FILES[pair]).write_bytes(data)
        digests.append(hashlib.sha256(data).hexdigest())
    return tuple(digests)


@pytest.fixture
def pair(tmp_path):
    paths = [
        indexed(
            tmp_path,
            "a",
            [
                "1 1 s1 C T 33 PASS . GT 1|0 1|1",
                "1 2 s2 G C 22 PASS . GT 1|1 0|1",
                "1 3 s3 T C 11 PASS . GT 1|0 .|1",
                "1 4 s4 A G 40 PASS . GT 0|1 1|1",
                "1 5 s5 T G 40 PASS . GT 0|1 1|1",
                "1 6 s6 A G,T,AC 90 PASS . GT 1|2 2|0",
                "1 7 s7 C T 50 PASS . GT 1|0 0|0",
                "1 8 s8 T TG 38 PASS . GT 0|0 0|1",
                "1 9 s9 A C 10 PASS . GT 0|1 0|0",
            ],
            names=("x", "y"),
            build="37",
        ),
        indexed(
            tmp_path,
            "b",
            [
                "chr1 11 m1 C T 35 PASS . GT:DP 1|1:20 0|0:10 1|0:30",
                "chr1 12 m2 C G 36 PASS . GT 0|1 0|1 0|0",
                "chr1 14 m4 A G 40 PASS . GT 1|1 0|0 1|0",
                "chr1 14 k4 A G 40 PASS . GT 0|0 1|0 1|0",
                "chr1 79 m7 G A 20 q20 . GT 1|0 1|0 0|1",
                "chr1 80 m6 T A,C 40 PASS . GT 1|1 1|2 0|2",
            ],
            names=("y", "z", "x"),
            build="38",
        ),
    ]
    with ExitStack() as stack:
        yield {
            k: stack.enter_context(GenotypePanel(p, genome_build=b))
            for k, p, b in zip(("old", "new"), paths, ("37", "38"), strict=True)
        }


def test_reciprocal_join_preserves_native_evidence_and_order(tmp_path, pair):
    digests = chains(tmp_path)
    (block,) = GenotypePanel.align(pair, "1", snv_chains=tmp_path, shared=True)
    assert block.shared_samples == ("x", "y")
    assert block.pos.tolist() == [1, 4, 6, 6, 7]
    assert block.alt.tolist() == ["T", "G", "G", "T", "T"]
    assert block.liftover.pos.tolist() == [11, 14, 80, 80, 79]
    assert block.liftover.strand.tolist() == ["+", "+", "-", "-", "-"]
    assert block.liftover.chain_sha256 == digests
    b = block["new"]
    assert b.samples == ("x", "y")
    assert b.indices.tolist() == [0, 2, 3, 4]
    assert b.batch.pos.tolist() == [11, 80, 80, 79]
    assert b.batch.chrom == "chr1"
    assert b.alt_index.tolist() == [1, 2, 1, 1]
    assert b.batch.ref.tolist() == ["C", "T", "T", "G"]
    assert b.batch.alt.tolist() == ["T", "A,C", "A,C", "A"]
    assert b.fields("DP")["DP"][0].tolist() == ["30", "20"]
    assert b.match_count.tolist() == [1, 2, 1, 1, 1]
    np.testing.assert_equal(
        b.dosage(), [[1, 2], [np.nan, np.nan], [1, 0], [0, 2], [1, 1]]
    )
    np.testing.assert_equal(b.batch.gt[1], [[0, 2], [1, 1]])
    assert b.filters.tolist()[-1] == "q20"


@pytest.mark.parametrize("size", [1, 2, 512])
def test_left_retains_nonmatches_without_allele_swapping(tmp_path, pair, size):
    chains(tmp_path)
    blocks = list(
        GenotypePanel.align(
            pair,
            "chr1",
            positions=[1, 2, 3, 4, 5, 6, 7, 8, 9],
            snv_chains=tmp_path,
            join="left",
            batch_size=size,
        )
    )

    def merged(get):
        return np.concatenate([get(b) for b in blocks]).tolist()

    assert all(len(b.pos) <= size for b in blocks)
    assert merged(lambda b: b.pos) == [1, 2, 3, 4, 5, 6, 6, 7, 9]
    assert merged(lambda b: b.liftover.pos) == [11, 12, 0, 14, 15, 80, 80, 79, 0]
    assert merged(lambda b: b["new"].position_count) == [1, 1, 0, 2, 0, 1, 1, 1, 0]
    assert merged(lambda b: b["new"].match_count) == [1, 0, 0, 2, 0, 1, 1, 1, 0]


def test_reverse_direction_and_same_build_secondary(tmp_path, pair):
    digests = chains(tmp_path)
    flipped = {"first": pair["new"], "target": pair["old"], "third": pair["new"]}
    (block,) = GenotypePanel.align(flipped, 1, 79, 80, snv_chains=tmp_path, shared=True)
    assert block.liftover.chain_sha256 == digests[::-1]
    assert block.liftover.source_build == "GRCh38"
    assert block.liftover.target_build == "GRCh37"
    assert block.liftover.pos.tolist() == [7, 6, 6]
    assert block.shared_samples == ("y", "x")
    np.testing.assert_equal(block["third"].dosage(), block["first"].dosage())
    assert block["third"].batch.pos.tolist() == [79, 80, 80]
    assert block["target"].batch.pos.tolist() == [7, 6, 6]


def test_opt_in_and_chain_requirements(tmp_path, pair):
    with pytest.raises(ValueError, match="same genome build"):
        list(GenotypePanel.align(pair, 1))
    with pytest.raises(ValueError, match="snv_chains"):
        list(GenotypePanel.align(pair, 1, snv_chains=tmp_path, join="outer"))
    with pytest.raises(FileNotFoundError):
        list(GenotypePanel.align(pair, 1, snv_chains=tmp_path))
    x = pair["old"]
    with pytest.raises(ValueError, match="two builds"):
        list(GenotypePanel.align({"a": x, "b": x}, 1, snv_chains=tmp_path))


def single_site_chains(tmp_path, old, new, *, returning=None, extra=""):
    forward = f"chain 10 {old} + 0 1 {new} + 10 11 1\n1\n\n" + extra
    reverse = f"chain 10 {returning or new} + 10 11 {old} + 0 1 1\n1\n"
    for key, text in [(("GRCh37", "GRCh38"), forward), (("GRCh38", "GRCh37"), reverse)]:
        (tmp_path / CHAIN_FILES[key]).write_bytes(gzip.compress(text.encode()))


@pytest.mark.parametrize(
    "old,new,options,error",
    [
        ("chr1 248956422", "chr1 249250621", {}, "contradicts GRCh37"),
        (
            "chr1 100",
            "chr1 100",
            {"returning": "chr1 200"},
            "Conflicting chain lengths",
        ),
        ("chr1 100", "chr1 5", {"returning": "chr1 100"}, "Invalid chain interval"),
        (
            "chr1 100",
            "chr1 100",
            {"extra": "chain 1 1 100 + 0 1 chr1 100 + 20 21 2\n1\n"},
            "aliases",
        ),
    ],
)
def test_reciprocal_hit_requires_consistent_chains(
    tmp_path, pair, old, new, options, error
):
    single_site_chains(tmp_path, old, new, **options)
    with pytest.raises(liftover.LiftoverConfigurationError, match=error):
        next(GenotypePanel.align(pair, 1, snv_chains=tmp_path))


@pytest.mark.parametrize("chrom", ["1", "chr1"])
def test_repeated_prefix_is_a_different_chromosome(tmp_path, pair, chrom):
    single_site_chains(tmp_path, "chr1 100", "chrchr1 100")
    (block,) = GenotypePanel.align(pair, chrom, end=1, snv_chains=tmp_path, join="left")
    assert block.liftover.pos.tolist() == [0]
    assert block["new"].match_count.tolist() == [0]


@pytest.mark.parametrize(
    "declaration,compatible",
    [
        ("length=16569", False),
        (f"M5={PRIMARY['GRCh37']['MT'][1].upper()}", False),
        ("length=16571", True),
    ],
)
def test_mitochondrial_reference_must_match_each_chain_side(
    tmp_path, declaration, compatible
):
    single_site_chains(tmp_path, "chrM 16571", "chrM 16569")
    old = write(
        tmp_path,
        "a",
        ["MT 1 . A T . PASS . GT 1"],
        build="GRCh37",
        samples=("s",),
        metadata=f"##contig=<ID=MT,{declaration}>\n",
    )
    new = write(
        tmp_path,
        "b",
        ["chrM 11 . A T . PASS . GT 1"],
        build="GRCh38",
        samples=("s",),
        metadata="##contig=<ID=chrM,length=16569>\n",
    )
    with (
        GenotypePanel(old, genome_build="37") as a,
        GenotypePanel(new, genome_build="38") as b,
    ):
        for panels, pos in [({"a": a, "b": b}, 11), ({"b": b, "a": a}, 1)]:
            stream = GenotypePanel.align(panels, "M", snv_chains=tmp_path)
            if not compatible:
                with pytest.raises(ValueError, match="chain and VCF contig lengths"):
                    next(stream)
            else:
                (block,) = stream
                assert block.liftover.pos.tolist() == [pos]
                assert block["a"].dosage().tolist() == [[1]]


def test_closing_panel_releases_chain_indexes_while_iterator_is_held(
    tmp_path, monkeypatch
):
    chains(tmp_path)
    refs = []
    init = LocalChainPair.__init__

    def track(self, *args):
        init(self, *args)
        refs.append(weakref.ref(self))

    monkeypatch.setattr(LocalChainPair, "__init__", track)
    a = indexed(tmp_path, "a", ["1 1 . C T . PASS . GT 1"], build="37")
    b = indexed(tmp_path, "b", ["1 11 . C T . PASS . GT 1"], build="38")
    with GenotypePanel(a, genome_build="37") as old:
        with GenotypePanel(b, genome_build="38") as new:
            stream = GenotypePanel.align(
                {"a": old, "b": new}, 1, snv_chains=tmp_path, batch_size=1
            )
            assert next(stream).liftover.pos.tolist() == [11]
        gc.collect()
        assert refs[0]() is None
        assert list(stream) == []


def test_reuse_chain_snapshot_across_queries_and_validate_direction(tmp_path, pair):
    digests = chains(tmp_path)
    shared = LocalChainPair(tmp_path, "hg19", "hg38")
    reverse = LocalChainPair(tmp_path, "hg38", "hg19")
    for filename in CHAIN_FILES.values():
        (tmp_path / filename).unlink()
    for pos, expected in [(1, 11), (6, 80), (7, 79)]:
        (block,) = GenotypePanel.align(
            pair, "1", pos, pos, snv_chains=shared, shared=True
        )
        assert block.liftover.pos.tolist() == [expected] * len(block.pos)
        assert block.liftover.chain_sha256 == digests
        assert block.shared_samples == ("x", "y")
        assert block["new"].dosage().shape == (len(block.pos), 2)
        assert shared.map_position("1", pos)[1] == expected

    with pytest.raises(FileNotFoundError):
        next(GenotypePanel.align(pair, 1, snv_chains=tmp_path))
    with pytest.raises(ValueError, match="direction"):
        next(GenotypePanel.align(pair, 1, snv_chains=reverse))
    flipped = dict(reversed(list(pair.items())))
    (block,) = GenotypePanel.align(flipped, "1", 11, 11, snv_chains=reverse)
    assert block.liftover.pos.tolist() == [1]
    assert block.liftover.chain_sha256 == digests[::-1]
    for name, value in (
        ("source_build", "GRCh38"),
        ("target_build", "GRCh37"),
        ("chain_sha256", digests[::-1]),
    ):
        with pytest.raises(AttributeError):
            setattr(shared, name, value)


def test_consistent_bare_chain_names_join_prefixed_records(tmp_path, pair):
    single_site_chains(tmp_path, "1 100", "1 100")
    chains = LocalChainPair(tmp_path, "37", "38")
    (block,) = GenotypePanel.align(pair, "chr1", 1, 1, snv_chains=chains, shared=True)
    assert block.pos.tolist() == [1]
    assert block.liftover.pos.tolist() == [11]
    assert block["new"].dosage().tolist() == [[1, 2]]
