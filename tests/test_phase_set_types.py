"""PS identity follows the declared VCF field type and sample scope."""

import json

import pysam
import pytest

from genomi import Callsets, GenotypePanel, project_haplotypes

TEXT = '##FORMAT=<ID=PS,Number=1,Type=String,Description="phase set">'
NUMBER = TEXT.replace("String", "Integer")
SEPARATE = (("AGG", "ATGC"),)
LINKED = (("AGC", "ATGG"),)


def fixture(first="strand_01", second="strand_01", *, declaration=TEXT, phased=True):
    gt = "0|1" if phased else "0/1"
    lines = [
        "##fileformat=VCFv4.3",
        "##reference=GRCh38",
        "##contig=<ID=12,length=100>",
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
        *declaration.splitlines(),
        "#CHROM POS ID REF ALT QUAL FILTER INFO FORMAT sample".replace(" ", "\t"),
        f"12 4 . A AT . PASS . GT:PS 1|0:{first}".replace(" ", "\t"),
        f"12 6 . C G . PASS . GT:PS {gt}:{second}".replace(" ", "\t"),
    ]
    return "\n".join(lines) + "\n"


def evaluate(text):
    return project_haplotypes(
        Callsets.decode(text, 12, 4, 6, genome_build="GRCh38"), "AGC"
    )


def test_typed_identity_across_readers(tmp_path):
    path = tmp_path / "haplotypes.vcf"
    path.write_text(fixture())
    indexed = pysam.tabix_index(str(path), preset="vcf")
    with pysam.VariantFile(indexed) as source:
        records = list(source.fetch("12", 3, 6))
        direct = Callsets.decode(records, "12", 4, 6, genome_build="GRCh38")
        decoder = Callsets.decoder(source.header, genome_build="GRCh38")
        decoded = decoder(records, "12", 4, 6)
    with Callsets({"calls": indexed}, genome_build="GRCh38") as calls:
        single = calls.query("12", 4, 6)["calls"]
        join = next(calls.join_sites([{"chrom": 12, "pos": 4, "end": 6}]))["samples"][
            "calls"
        ]
    for data in direct, decoded, single, join:
        assert [r["phase_set_type"] for r in data["records"]] == ["String"] * 2
        assert [r["sample"]["PS"] for r in data["records"]] == ["strand_01"] * 2
        restored = json.loads(json.dumps(data))
        assert project_haplotypes(restored, "AGC").pairs == SEPARATE
    assert evaluate(fixture().replace("0|1:", "1|0:")).pairs == LINKED


def test_declared_labels_preserve_spelling():
    both = tuple(sorted(SEPARATE + LINKED))
    for a, b in [
        ("x", "X"),
        ("1", "01"),
        ("+3", "3"),
        ("p%3Aq", "q"),
        ("block", "."),
        (".", "."),
    ]:
        assert evaluate(fixture(a, b)).pairs == both
    assert evaluate(fixture(phased=False)).pairs == both
    assert evaluate(fixture("007", "7", declaration=NUMBER)).pairs == SEPARATE
    assert evaluate(fixture("007", "7", declaration="")).pairs == SEPARATE
    assert (
        evaluate(fixture("12345678901234567890", "12345678901234567890")).pairs
        == SEPARATE
    )


@pytest.mark.parametrize(
    "header",
    [
        "",
        NUMBER,
        TEXT.replace("Number=1", "Number=."),
        TEXT.replace("String", "Float"),
        TEXT + "\n" + NUMBER,
        NUMBER + "\n" + TEXT,
        TEXT + "\n" + TEXT,
        TEXT.replace("Number=1", "Number=1,Number=1"),
        TEXT.rstrip(">"),
    ],
)
def test_unknown_or_incompatible_type_does_not_authorize_arbitrary_labels(header):
    assert evaluate(fixture(declaration=header)).reason == "unsupported_phase"


def test_list_and_other_phase_annotations_still_block_projection():
    assert evaluate(fixture("one,two")).reason == "unsupported_phase"
    extra = (
        fixture().replace("GT:PS", "GT:PS:PSL").replace(":strand_01", ":strand_01:a,b")
    )
    assert evaluate(extra).reason == "unsupported_phase"


def test_panel_and_raw_text_keep_label_scope(tmp_path):
    path = tmp_path / "panel.vcf"
    path.write_text(
        fixture("07", "7")
        .replace("FORMAT\tsample", "FORMAT\tsample\tsecond")
        .replace("1|0:07\n", "1|0:07\t0|1:07\n")
        .replace("0|1:7\n", "0|1:7\t1|0:07\n")
    )
    indexed = pysam.tabix_index(str(path), preset="vcf")
    with GenotypePanel(indexed, genome_build="GRCh38") as panel:
        result = panel.phase_blocks("12", batch_size=1)
    assert result.field("PS").tolist() == [["07", "07"], ["7", "07"]]
    assert result.block[:, 0].tolist() == [result.UNLINKED] * 2
    assert result.block[0, 1] == result.block[1, 1] >= 0
    with Callsets(
        {"a": indexed, "b": indexed},
        samples={"a": "sample", "b": "second"},
        genome_build="GRCh38",
    ) as calls:
        data = calls.query(12, 4, 6)
    assert len(project_haplotypes(data["a"], "AGC").pairs) == 2
    assert project_haplotypes(data["b"], "AGC").pairs == SEPARATE
