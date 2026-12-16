"""Read equivalence is a property of every record and its multiplicity."""

from pathlib import Path
from types import SimpleNamespace

import pysam
import pytest

from genomi.active_genome_index.source_intake import read_identity
from genomi.active_genome_index.source_intake.read_identity import (
    alignment_signature, validate_fastq_pair, verify_read_origin,
)


def fixture(tmp_path):
    header = {"HD": {"VN": "1.6"}, "SQ": [{"SN": "1", "LN": 300}]}
    bam = tmp_path / "reads.bam"
    with pysam.AlignmentFile(str(bam), "wb", header=header) as stream:
        for flag in [147, 99]:
            for index in reversed(range(514)):
                row = pysam.AlignedSegment()
                row.query_name = f"r{index}"
                row.flag = flag
                row.query_sequence = "AAGT" if flag == 99 else "TACC"
                row.reference_id = row.next_reference_id = 0
                row.reference_start = 3
                row.mapping_quality = 60
                row.cigarstring = "4M"
                row.query_qualities = pysam.qualitystring_to_array("ABCD")
                stream.write(row)
    return SimpleNamespace(
        alignment=bam, reference=None,
        member=SimpleNamespace(ordinal=17, read_signature=alignment_signature(bam)),
    )


def lane(tmp_path, *, count=514, altered=None):
    pair = [tmp_path / "example.1.fq", tmp_path / "example.2.fq"]
    for mate, path in enumerate(pair, 1):
        with path.open("w") as stream:
            for i in range(count):
                name = f"r{i}"
                bases, qualities = ("AAGT", "ABCD") if mate == 1 else ("GGTA", "DCBA")
                if i == count - 1:
                    if altered == "identity":
                        name = "r0"
                    if altered == "qualities":
                        qualities = "III!"
                    if altered == "bases":
                        bases = "ATTT"
                stream.write(f"@{name}/{mate}\n{bases}\n+\n{qualities}\n")
    return tuple(pair)


def check(tmp_path, part, **options):
    paths = lane(tmp_path, **options)
    return verify_read_origin(paths, validate_fastq_pair(*paths), [part], Path(tmp_path))


def test_quality_direction_order_and_multiplicity_are_part_of_full_comparison(tmp_path):
    part = fixture(tmp_path)
    assert check(tmp_path, part) == {"relationship": "same_reads", "member": 17, "compared_read_count": 1028}
    for change in ("identity", "qualities", "bases"):
        with pytest.raises(ValueError, match="aligned_read_sequence_mismatch"):
            check(tmp_path, part, altered=change)


@pytest.mark.parametrize("threshold", [4, 65536])
@pytest.mark.parametrize("fmt", ["bam", "cram"])
def test_lane_only_claims_a_verified_subset(tmp_path, monkeypatch, threshold, fmt):
    part = fixture(tmp_path)
    if fmt == "cram":
        reference = tmp_path / "sample.fa"
        reference.write_text(">1\n" + "A" * 300 + "\n")
        pysam.faidx(str(reference))
        cram = tmp_path / "reads.cram"
        pysam.view("-C", "-T", str(reference), "-o", str(cram), str(part.alignment), catch_stdout=False)
        part.alignment = cram
        part.reference = reference.rename(tmp_path / "verified-reference.fa")
        assert alignment_signature(cram, part.reference) == part.member.read_signature
    monkeypatch.setattr(read_identity, "_SMALL", threshold)
    assert check(tmp_path, part, count=513)["relationship"] == "verified_subset"
    with pytest.raises(ValueError, match="aligned_read_sequence_mismatch"):
        check(tmp_path, part, count=513, altered="identity")
