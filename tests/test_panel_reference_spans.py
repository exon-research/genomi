"""Panel dosage requires the complete REF, independent of the ALT representation."""

import numpy as np
import pysam
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.mark.parametrize(
    ("chrom", "limit", "build", "declared", "reason"),
    [
        ("chrUn", 20, "GRCh38", 20, "outside_declared_contig"),
        ("chr1", 248956422, "GRCh38", None, "outside_assembly_contig"),
        ("chrM", 16571, "GRCh37", 16571, "outside_declared_contig"),
    ],
)
def test_panel_observations_require_the_whole_reference(
    tmp_path, chrom, limit, build, declared, reason
):
    length = f",length={declared}" if declared else ""
    metadata = (
        f"{build}\n##contig=<ID={chrom}{length}>\n"
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">'
    )
    rows = [
        f"{chrom} {limit - 1} fits AT A,ATG . PASS . GT 1/2 0/0",
        f"{chrom} {limit} crosses TC T,TG . PASS . GT 1/2 0/0",
    ]
    files = [
        indexed(tmp_path, name, rows, names=("x", "y"), build=metadata, csi=csi)
        for name, csi in [("first", False), ("other", True)]
    ]
    alias = chrom.removeprefix("chr")
    with (
        GenotypePanel(files[0], genome_build=build) as a,
        GenotypePanel(files[1], genome_build=build, samples=("y", "x")) as b,
    ):
        panels = {"a": a, "b": b}
        (valid,) = a.batches(alias, positions=[limit - 1])
        assert valid.dosage().tolist() == [[1, 0]]
        (block,) = GenotypePanel.align(
            panels, alias, positions=[limit - 1], shared=True
        )
        assert block["b"].dosage().tolist() == [[1, 0], [1, 0]]
        for scan in (
            a.batches(alias, positions=[limit]),
            b.batches(alias),
            GenotypePanel.align(panels, alias),
            GenotypePanel.align(panels, alias, join="outer"),
        ):
            with pytest.raises(ValueError, match=reason):
                list(scan)
        with pytest.raises(ValueError, match=reason):
            with a.arrays(alias, workspace=tmp_path, positions=[limit]):
                pytest.fail("An invalid REF cannot produce an array")
    with pysam.VariantFile(str(files[0])) as stream:
        records = GenotypePanel.decode(stream, genome_build=build, batch_size=1)
        assert next(records).dosage(2).tolist() == [[1, 0]]
        with pytest.raises(ValueError, match=reason):
            next(records)


def test_terminal_insertion_and_symbolic_siblings_use_only_literal_ref(tmp_path):
    file = indexed(
        tmp_path,
        "mixed",
        [
            "chrUn 19 record A AGT,<DEL>,<NON_REF> . PASS END=20 GT 1/2 0/1 0/3",
            "chrUn 20 terminal T TC,T]chr2:1],* . PASS . GT 1/1 0/2 0/3",
        ],
        names=("x", "y", "z"),
        build="GRCh38\n##contig=<ID=Un,length=20>",
    )
    with GenotypePanel(file, genome_build="GRCh38") as panel:
        (batch,) = panel.batches("Un")
        np.testing.assert_equal(batch.dosage(), [[1, 1, np.nan], [2, 0, 0]])
        assert batch.dosage(2)[1].tolist() == [0, 1, 0]
