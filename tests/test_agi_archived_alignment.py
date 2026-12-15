"""Native BAM/CRAM archive inspection without either original alignment."""

import json
from pathlib import Path
import shutil
import zipfile

import pytest

from genomi.operations.registry.errors import OperationError
from tests.test_agi_originals import publish
from tests.test_agi_preservation import operation, verify, isolated as isolated
from tests.test_multi_alignment import alignments
from tests.test_multi_intake import delivery, group


pytestmark = pytest.mark.skipif(
    not shutil.which("samtools") or not shutil.which("bcftools"), reason="native alignment callers",
)


@pytest.mark.parametrize("fmt", ["bam", "cram"])
@pytest.mark.parametrize("container", [True, False])
def test_inspection_after_both_originals_and_intermediates_are_gone(tmp_path, fmt, container):
    fasta, bam, cram = alignments(tmp_path)
    source = bam if fmt == "bam" else cram
    if container:
        with zipfile.ZipFile("packet.zip", "w") as target:
            target.write(source, f"nested/reads.{fmt}")
        source = Path("packet.zip")
    publish(str(source), genome_build="GRCh38", reference_fasta=str(fasta), storage_mode="complete")
    for path in {bam, cram, source}:
        path.unlink()
    result = verify()
    assert result["alignment_depth_runs"] == 2
    options = dict(member=0, region="chr1:111", limit=2)
    if fmt == "cram":
        with pytest.raises(OperationError) as missing:
            operation("inspect_reads", **options)
        assert missing.value.details["reason"] == "local_reference_required"
        options["reference_fasta"] = str(fasta)
    result = operation("inspect_reads", **options)
    assert result["overlapping_primary_reads"] == 24
    assert result["base_counts"] == [{"pos": 111, "G": 24}]
    assert len(result["observations"]) == 2
    assert result["truncated"] is True
    assert result["access"] == ("temporary_container" if container else "sequential_stream")
    assert "synthetic" not in json.dumps(result)
    assert "variant-1" not in json.dumps(result)
    assert not list(Path("home").rglob("*.bam"))


def test_combined_archive_selects_one_exact_member(tmp_path):
    fasta, bam, cram = alignments(tmp_path)
    files = group(*delivery(), {"path": str(bam)}, {"path": str(cram)})
    response = publish(files, reference_fasta=str(fasta), storage_mode="complete")
    for item in files["members"]:
        Path(item["path"]).unlink()
    for member in response["members"]:
        options = dict(member=member["member"], region="1:111", reference_fasta=str(fasta))
        if member["role"] == "alignment":
            result = operation("inspect_reads", **options)
            assert result["format"] == member["source_format"]
            assert result["overlapping_primary_reads"] == 24
        else:
            with pytest.raises(OperationError) as error:
                operation("inspect_reads", **options)
            assert error.value.details["reason"] == "alignment_member_required"


def test_stream_drains_beyond_the_pipe_and_discloses_only_bounded_rows(tmp_path):
    import random
    import pysam
    from genomi.active_genome_index import archive
    from genomi.active_genome_index.archived_alignment import inspect
    from genomi.active_genome_index.identity import source_content_sha256

    path = tmp_path / "archive.bam"
    rng = random.Random(1729)
    header = {"HD": {"VN": "1.6"}, "SQ": [{"SN": "1", "LN": 1500}]}
    with pysam.AlignmentFile(str(path), "wb", header=header) as stream:
        for index in range(11000):
            row = pysam.AlignedSegment()
            row.query_name = f"private-{index}-{rng.getrandbits(128):032x}"
            row.query_sequence = "A" + "".join(rng.choices("ACGT", k=149))
            row.query_qualities = pysam.qualitystring_to_array("".join(rng.choices("ABCDEF", k=150)))
            row.reference_id = 0
            row.reference_start = 100
            row.cigarstring = "150M"
            stream.write(row)
    assert path.stat().st_size > 1024 * 1024
    digest = source_content_sha256(path)
    key = archive.capture([(path, digest)])
    path.unlink()
    result = inspect(key, digest, "bam", "1:101", 1, None)
    assert result["access"] == "sequential_stream"
    assert len(result["observations"]) == 1
    assert result["truncated"]
    assert result["base_counts"] == [{"pos": 101, "A": 11000}]
    with pytest.raises(ValueError, match="alignment_contig_missing_or_ambiguous"):
        inspect(key, digest, "bam", "2:101", 1, None)
