"""Number=A and R sample fields follow literal allele matches across indexed panels."""

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


AD = r'##FORMAT=<Description="Depth, \"Type=String\",Number=A,ID=XX",Type=Integer,ID=AD,Number=R>'
AF = '##FORMAT=<ID=AF,Number=A,Type=Float,Description="Frequency">'
HEADER = f"GRCh38\n{AD}\n{AF}"


def blocks(left, right, **options):
    with (
        GenotypePanel(left, genome_build="GRCh38") as a,
        GenotypePanel(right, genome_build="GRCh38") as b,
    ):
        return list(GenotypePanel.align({"a": a, "b": b}, 1, **options))


@pytest.mark.parametrize("size", [1, 10])
@pytest.mark.parametrize("preselect", [True, False])
def test_allele_and_sample_reordering_after_close(tmp_path, size, preselect):
    left = indexed(
        tmp_path,
        "left",
        ["1 10 . T A,G . PASS . GT:AD:AF ./.:2,3,5:.3,.5 1/2:.,.,4:.2,."],
        names=("s1", "s2"),
        build=HEADER,
    )
    right = indexed(
        tmp_path,
        "right",
        [
            "1 10 . T G,*,A,<NON_REF> . q . AF:AD "
            ".,0,.2,.:.,4,0,.,. bad:bad 5e-1,0,.3,0:2,5,0,3,0"
        ],
        names=("s2", "extra", "s1"),
        build=HEADER,
        csi=True,
    )
    parts = blocks(left, right, batch_size=size, shared=preselect)
    assert [a for b in parts for a in b.alt] == ["A", "G"]
    for label in ("a", "b"):
        depths = [b[label].allele_field("AD", shared=not preselect) for b in parts]
        freqs = [b[label].allele_field("AF", shared=not preselect) for b in parts]
        assert all(f.ref is None for f in freqs)
        np.testing.assert_equal(np.vstack([d.ref for d in depths]), [[2, np.nan]] * 2)
        np.testing.assert_equal(
            np.vstack([d.alt for d in depths]), [[3, np.nan], [5, 4]]
        )
        np.testing.assert_equal(
            np.vstack([f.alt for f in freqs]), [[0.3, 0.2], [0.5, np.nan]]
        )
    calls = parts[0]["b"]
    assert np.isnan(calls.dosage()).all()
    assert calls.fields("AD", shared=True)["AD"][0].tolist() == [
        "2,5,0,3,0",
        ".,4,0,.,.",
    ]
    raw = calls.numeric_fields("AF", shared=True)["AF"]
    np.testing.assert_equal(raw.values[0, 0], [0.5, 0, 0.3, 0])
    if preselect:
        assert calls.samples == ("s1", "s2")
        assert calls.batch.samples == calls.samples
        assert calls.dosage().shape[1] == 2
    else:
        with pytest.raises(ValueError, match="FORMAT/AD"):
            calls.allele_field("AD")  # Malformed value in the unshared column.


@pytest.mark.parametrize("size", [1, 10])
def test_union_dots_omitted_and_ambiguous_matches(tmp_path, size):
    left = indexed(
        tmp_path,
        "left",
        [
            "1 1 . A G . PASS . GT:AD:AF ./.:.:. 0/1",
            "1 2 . C G . PASS . GT 0/1 0/1",
            "1 3 . C T . PASS . AD invalid invalid",
            "1 3 . C T . PASS . AD 1,2 3,4",
            "1 5 . G T . PASS . AD 0,6 3,.",
        ],
        names=("s1", "s2"),
        build=HEADER,
    )
    right = indexed(tmp_path, "right", ["1 4 . G T . PASS . GT 0/1"])
    parts = blocks(left, right, join="outer", batch_size=size)
    calls = [b["a"] for b in parts]
    assert np.concatenate([c.match_count for c in calls]).tolist() == [1, 1, 2, 0, 1]
    for c in calls:
        assert c.allele_field("AD", shared=True, max_bytes=1).alt.shape == (
            len(c.match_count),
            0,
        )
    depths = [c.allele_field("AD") for c in calls]
    missing = [[np.nan, np.nan]] * 4
    np.testing.assert_equal(np.vstack([d.ref for d in depths]), missing + [[0, 3]])
    np.testing.assert_equal(np.vstack([d.alt for d in depths]), missing + [[6, np.nan]])


def single(tmp_path, text="1,2,3", header=HEADER):
    left = indexed(
        tmp_path, "left", [f"1 1 . A T,* . PASS . GT:AD 0/1:{text}"], build=header
    )
    right = indexed(
        tmp_path,
        "right",
        ["1 1 . A T . PASS . AD 0.1"],
        build="GRCh38\n##FORMAT=<ID=AD,Number=A,Type=Float>",
    )
    return blocks(left, right)[0]


@pytest.mark.parametrize(
    "metadata",
    [
        "",
        "##INFO=<ID=AD,Number=R,Type=Integer>",
        AD + "\n" + AD,
        AD + "\n##FORMAT=<ID=AD,Number=A,Type=Integer>",
        "##FORMAT=<ID=AD,Type=Integer>",
        "##FORMAT=<ID=AD,Number=R>",
        "##FORMAT=<ID=AD,Number=A,Number=R,Type=Integer>",
        "##FORMAT=<ID=AD,Number=R,Type=Float,Type=Integer>",
        "##FORMAT=<ID=AD,Number=R,Type=String>",
        "##FORMAT=<ID=AD,Number=R,Type=.>",
        "##FORMAT=<ID=AD,Number=R,Type=Real>",
        "##FORMAT=<ID=AD,Number=.,Type=Integer>",
        "##FORMAT=<ID=AD,Number=G,Type=Integer>",
        "##FORMAT=<ID=AD,Number=3,Type=Integer>",
        '##FORMAT=<ID=AD,Description="text,Number=R,Type=Integer">',
        '##FORMAT=<ID=AD,Number=R,Type=Integer,Description="truncated>',
    ],
)
def test_require_unambiguous_numeric_declaration_only_on_request(tmp_path, metadata):
    block = single(
        tmp_path, header=f"GRCh38\n{metadata}\n{AF}" if metadata else f"GRCh38\n{AF}"
    )
    calls = block["a"]
    with pytest.raises(ValueError, match="FORMAT/AD"):
        calls.allele_field("AD")
    np.testing.assert_equal(calls.dosage(), [[1]])
    np.testing.assert_equal(calls.numeric_fields("AD")["AD"].values, [[[1, 2, 3]]])
    assert np.isnan(calls.allele_field("AF").alt).all()
    np.testing.assert_equal(block["b"].allele_field("AD").alt, [[0.1]])


@pytest.mark.parametrize(
    "text",
    [
        "1,2",
        ".,.",
        "1,2,3,4",
        "1,,3",
        "1,2,3.0",
        "1,2,3e2",
        "1,2,2147483648",
        "1,2,-2147483641",
        "1,2,inf",
    ],
)
def test_validate_entire_vector_including_symbolic_sibling(tmp_path, text):
    calls = single(tmp_path, text)["a"]
    with pytest.raises(ValueError, match="FORMAT/AD"):
        calls.allele_field("AD")
    assert calls.fields("AD")["AD"][0, 0] == text


@pytest.mark.parametrize("text", ["1", "2,3,4", "2,NaN", "2,1e-999", "2,1e999"])
def test_number_a_requires_one_finite_value_or_dot_per_alt(tmp_path, text):
    calls = single(tmp_path, text, "GRCh38\n##FORMAT=<ID=AD,Number=A,Type=Float>")["a"]
    with pytest.raises(ValueError, match="FORMAT/AD"):
        calls.allele_field("AD")


def test_custom_key_and_signed_values_keep_raw_text(tmp_path):
    path = indexed(
        tmp_path,
        "custom",
        ["1 7 . A T,G . PASS . Score.X -2147483640,+2147483647"],
        build='GRCh38\n##FORMAT=<ID=Score.X,Source="a,b",Type=Integer,Number=A>',
    )
    calls = blocks(path, path)[0]["a"]
    values = calls.allele_field("Score.X")
    np.testing.assert_equal(values.alt[:, 0], [2147483647, -2147483640])
    values.alt[:] = 0
    assert calls.fields("Score.X")["Score.X"][0, 0] == "-2147483640,+2147483647"


def test_budget_covers_returned_arrays_only(tmp_path):
    block = single(tmp_path)
    for calls, size in [(block["a"], 16), (block["b"], 8)]:
        value = calls.allele_field("AD", max_bytes=size)
        assert value.alt.nbytes + (0 if value.ref is None else value.ref.nbytes) == size
        for limit in (size - 1, True, 0, 2.5):
            with pytest.raises(ValueError, match="max_bytes"):
                calls.allele_field("AD", max_bytes=limit)
        with pytest.raises(ValueError, match="shared"):
            calls.allele_field("AD", shared=1)
        for key in ("GT", "AD:AF", None):
            with pytest.raises(ValueError, match="FORMAT"):
                calls.allele_field(key)


@pytest.mark.parametrize(
    "metadata",
    [
        'ID=AD,Note=[x,Number=R,Type=Integer,tail=x],Description="Depth"',
        'Note=[x,ID=AD,Number=R,Type=Integer,tail=x],Description="Depth"',
        "ID=AD,Number=R,Type=Integer,Note=[x,y",
        "ID=AD,Number=R,Type=Integer,Note=x]",
    ],
)
def test_allele_selection_requires_top_level_fields(tmp_path, metadata):
    entry = single(tmp_path, header=f"GRCh38\n##FORMAT=<{metadata}>")
    with pytest.raises(ValueError, match="FORMAT/AD"):
        entry["a"].allele_field("AD")


def test_header_lists_preserve_independent_declarations(tmp_path):
    fields = r'Note=[x,[y,z],"a\",],b",Type=String],Type=Integer,ID=AD,Number=R'
    block = single(tmp_path, header=f"GRCh38\n##FORMAT=<{fields}>")
    np.testing.assert_equal(block["a"].allele_field("AD").alt, [[2]])
    path = indexed(
        tmp_path,
        "bounded",
        ["1 4 . A T . PASS . GT 0/1"],
        build="GRCh38\n##contig=<ID=1,length=3,Note=[x,length=5,y]>",
    )
    with GenotypePanel(path, genome_build="GRCh38") as panel:
        with pytest.raises(ValueError, match="contig"):
            list(panel.batches("1"))


def test_malformed_other_declaration_cannot_redefine_depth(tmp_path):
    metadata = '##FORMAT=<ID=AF,Number=A,Type=Float,Description="bad,ID=AD>'
    block = single(tmp_path, header=f"GRCh38\n{AD}\n{metadata}")
    np.testing.assert_equal(block["a"].allele_field("AD").ref, [[1]])
    with pytest.raises(ValueError, match="FORMAT/AF"):
        block["a"].allele_field("AF")


@pytest.mark.parametrize(
    "attrs", ['length=15"garbage"', "length=5,length=10", "length=5,Note=[x,length=8"]
)
def test_malformed_bounds_cannot_authorize_a_position(tmp_path, attrs):
    path = indexed(
        tmp_path,
        "bounds",
        ["1 4 . A T . PASS . GT 0/1"],
        build=f"GRCh38\n##contig=<ID=1,{attrs}>",
    )
    with pytest.raises(ValueError, match="contig"):
        with GenotypePanel(path, genome_build="GRCh38") as panel:
            list(panel.batches("1"))
