"""Synthetic single-sample alignments actually encoded by htslib."""

import gzip
import shutil
import zipfile
from pathlib import Path

import pysam
import pytest

from genomi.active_genome_index.alignment import materialize_bam_variant_vcf
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import detect_source, parse_source
from genomi.active_genome_index.source_intake.multi_alignment import (
    AlignmentDependencyError,
    iter_depth_tiles,
    prepare_alignment,
    validate_fastq_pair,
)


@pytest.fixture(autouse=True)
def local_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))


def alignments(tmp_path, *, mixed=False):
    reference = tmp_path / "local.fa"
    reference.write_text(">1\n" + "A" * 300 + "\n")
    pysam.faidx(str(reference))
    header = {
        "HD": {"VN": "1.6", "SO": "coordinate"},
        "SQ": [{"SN": "1", "LN": 300}],
        "RG": [{"ID": "reads", "SM": "synthetic"}],
    }
    if mixed:
        header["RG"].append({"ID": "other", "SM": "different"})
    bam = tmp_path / "b.data"
    cram = tmp_path / "c.data"
    with pysam.AlignmentFile(str(bam), "wb", header=header) as stream:
        def put(name, start, flag=0, mapq=60, quality="I", mate=-1):
            row = pysam.AlignedSegment()
            row.query_name = name
            row.flag = flag
            row.query_sequence = "A" * 10 + "G" + "A" * 9
            row.reference_id = 0
            row.reference_start = start
            row.mapping_quality = mapq
            row.cigarstring = "20M"
            row.set_tag("RG", "reads")
            row.query_qualities = pysam.qualitystring_to_array(quality * 20)
            if mate >= 0:
                row.next_reference_id = 0
                row.next_reference_start = mate
                row.template_length = 30 if mate > start else -30
            stream.write(row)
        put("pair", 10, flag=99, mate=20)
        put("low-mapping", 10, mapq=2)
        put("low-base", 10, quality="!")
        for flag in [256, 512, 1024, 2048]:
            put(f"flag-{flag}", 10, flag=flag)
        put("pair", 20, flag=147, mate=10)
        for index in range(24):
            put(f"variant-{index}", 100)
    pysam.view("-C", "-T", str(reference), "-o", str(cram), str(bam), catch_stdout=False)
    return reference, bam, cram


def prepare(path, reference, work):
    return prepare_alignment(path, reference_fasta=reference, mate=None, work=work, genome_build="GRCh38")


def test_bam_cram_and_archive_produce_identical_filtered_fragment_depth(tmp_path):
    reference, bam, cram = alignments(tmp_path)
    archive = tmp_path / "example.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.write(cram, "nested/reads.cram")
    for original, kind in [(bam, "bam"), (cram, "cram"), (archive, "cram")]:
        assert detect_source(original).source_format == kind
        work = tmp_path / original.stem
        result, fasta, sample = prepare(original, reference, work)
        assert sample == "synthetic"
        assert fasta == reference.resolve()
        assert list(iter_depth_tiles(result, reference)) == [("1", 11, 40, 1), ("1", 101, 120, 24)]
        if original == archive:
            assert result.read_bytes() == cram.read_bytes()
        else:
            assert result.samefile(original)


def test_alignment_requires_matching_local_reference_and_single_sample(tmp_path):
    reference, bam, cram = alignments(tmp_path)
    wrong = tmp_path / "other.fa"
    wrong.write_text(">1\n" + "C" * 300 + "\n")
    with pytest.raises(ValueError, match="M5"):
        prepare(cram, wrong, tmp_path / "work")
    with pytest.raises(ValueError, match="verified local reference"):
        list(iter_depth_tiles(cram))
    with pytest.raises(ValueError, match="M5"):
        list(iter_depth_tiles(cram, wrong))
    with pytest.raises(ValueError, match="local regular file"):
        prepare(cram, Path("https://example.invalid/fa"), tmp_path / "work")
    with pytest.raises(AlignmentDependencyError) as exc:
        prepare(cram, None, tmp_path / "work")
    assert exc.value.result["status"] == "requires_library_install"
    short = tmp_path / "short.fa"
    short.write_text(">1\nACGT\n")
    with pytest.raises(ValueError, match="length"):
        prepare(bam, short, tmp_path / "work")
    reference, bam, _ = alignments(tmp_path, mixed=True)
    with pytest.raises(ValueError, match="single sample"):
        prepare(bam, reference, tmp_path / "work")


def test_fastq_pair_validates_all_ids_labels_and_counts(tmp_path):
    left, right = tmp_path / "L.fq.gz", tmp_path / "R.fq.gz"
    def record(name):
        return f"@{name}\nATCG\n+\nIIII\n".encode()
    left.write_bytes(gzip.compress(record("a/1") + record("b 1:N:0:1")))
    right.write_bytes(gzip.compress(record("a/2") + record("b 2:N:0:1")))
    validate_fastq_pair(left, right)
    for data in [record("a/2"), record("a/2") + record("z/2"), record("a/1") + record("b/2")]:
        right.write_bytes(gzip.compress(data))
        with pytest.raises(ValueError, match="FASTQ"):
            validate_fastq_pair(left, right)


@pytest.mark.skipif(not (shutil.which("samtools") and shutil.which("bcftools")), reason="local variant caller")
def test_cram_single_file_calls_variants_and_indexes_them(tmp_path):
    reference, _, cram = alignments(tmp_path)
    result = parse_source(cram, reference_fasta=reference)
    assert (result["status"], result["source_format"]) == ("completed", "cram")
    reader = open_reader(result["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.VARIANT)
    assert reader.summary()["metadata"]["source_format"] == "cram"
    assert reader.query_variant("1", 111, "A", "G")[0]["genotype"] == "1/1"


@pytest.mark.skipif(not (shutil.which("samtools") and shutil.which("bcftools")), reason="local variant caller")
@pytest.mark.parametrize("fmt", ["bam", "cram"])
def test_streaming_calls_use_relocated_reference_and_bgzf(tmp_path, fmt):
    reference, bam, cram = alignments(tmp_path)
    alignment = cram if fmt == "cram" else bam
    # CRAM's embedded URI no longer points at a file. All consumers must
    # use the local FASTA supplied to this import, even without a suffix.
    relocated = reference.rename(tmp_path / "relocated.fa")
    path = tmp_path / "work" / "calls.vcf.gz"
    called = materialize_bam_variant_vcf(alignment, relocated, path)
    assert called["source_format"] == fmt
    assert Path(called["commands"][0][-1]).samefile(alignment)
    with pysam.BGZFile(str(path), "rb") as stream:
        sites = [row.split(b"\t") for row in stream if not row.startswith(b"#")]
    assert any(row[1] == b"111" and row[4] == b"G" for row in sites)
    assert list(iter_depth_tiles(alignment, relocated))[-1] == ("1", 101, 120, 24)


def test_depth_splits_on_insertions_skips_low_bases_and_mate_gaps(tmp_path):
    bam = tmp_path / "mixed.bam"
    header = {"HD": {"VN": "1.6", "SO": "coordinate"}, "SQ": [{"SN": "1", "LN": 100}]}
    with pysam.AlignmentFile(str(bam), "wb", header=header) as out:
        for start, flag, cigar, seq, qual in (
            (0, 99, "6M", "AAAAAA", "II!III"),
            (1, 147, "6M", "AAAAAA", "IIIIII"),
            (1, 0, "1S2M1I1M2D2M", "AATAAGG", "IIIIIII"),
            (9, 0, "2M3N2M", "ANAG", "IIII"),
        ):
            read = pysam.AlignedSegment()
            read.query_name = "pair" if flag else "single"
            read.reference_start = start
            read.reference_id = 0
            read.flag = flag
            read.mapping_quality = 30
            read.query_sequence = seq
            read.query_qualities = pysam.qualitystring_to_array(qual)
            read.cigarstring = cigar
            out.write(read)
    assert list(iter_depth_tiles(bam)) == [
        ("1", 1, 1, 1), ("1", 2, 4, 2), ("1", 5, 6, 1),
        ("1", 7, 7, 2), ("1", 8, 8, 1), ("1", 10, 10, 1), ("1", 15, 16, 1),
    ]


@pytest.mark.skipif(not (shutil.which("samtools") and shutil.which("bwa-mem2")), reason="local FASTQ aligner")
def test_real_paired_fastq_alignment_reuses_sorted_bam(tmp_path):
    import random

    sequence = "".join(random.Random(1729).choices("ACGT", k=3000))
    reference = tmp_path / "local.fa"
    reference.write_text(f">1\n{sequence}\n")
    left, right = tmp_path / "sample_R1.fastq", tmp_path / "sample_R2.fastq"
    reverse = sequence[475:600][::-1].translate(str.maketrans("AGCT", "TCGA"))
    for path, key, read in [(left, 1, sequence[300:425]), (right, 2, reverse)]:
        path.write_text(f"@pair/{key}\n{read}\n+\n" + ("I" * 125) + "\n")
    result, _, sample = prepare_alignment(
        left, mate=right, reference_fasta=reference, work=tmp_path / "work", genome_build="GRCh38",
    )
    assert sample is None
    assert list(iter_depth_tiles(result, reference)) == [("1", 301, 425, 1), ("1", 476, 600, 1)]
    timestamp = result.stat().st_mtime_ns
    assert prepare(left, reference, tmp_path / "work")[0].stat().st_mtime_ns == timestamp


@pytest.mark.skipif(not (shutil.which("samtools") and shutil.which("bcftools")), reason="local variant caller")
def test_variant_checkpoint_revalidates_inputs_and_output_bytes(tmp_path):
    import os

    reference, _, cram = alignments(tmp_path)
    output = tmp_path / "derived.vcf.gz"

    def derive():
        return materialize_bam_variant_vcf(cram, reference, output)

    original = derive()
    assert original["status"] == "completed"
    assert derive()["status"] == "cached"
    # Preserve size and mtime while modifying the callset.
    before = output.stat()
    output.write_bytes(bytes(before.st_size))
    os.utime(output, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert derive()["status"] == "completed"
    with pysam.BGZFile(str(output), "rb") as stream:
        assert b"\t111\t" in stream.read()
    manifest = Path(original["manifest_path"])
    manifest.write_bytes(b'{"incomplete":')
    assert derive()["status"] == "completed"
    assert derive()["status"] == "cached"
    reference.write_text(">1\n" + "T" * 300 + "\n")
    with pytest.raises(ValueError, match="M5"):
        derive()


def test_a_file_rewritten_in_place_within_one_clock_tick_gets_a_new_digest(tmp_path, monkeypatch):
    import os

    from genomi.runtime import paths

    source = tmp_path / "calls.vcf"
    source.write_bytes(b"first")
    before = source.stat()
    monkeypatch.setattr(paths.time, "time_ns", lambda: before.st_ctime_ns + 1_000_000)  # a millisecond after the write
    first = paths.vcf_content_hash(source)
    # The same size, modification time and change time: nothing a file system records tells the two apart.
    source.write_bytes(b"other")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    monkeypatch.setattr(type(source), "stat", lambda self, **_: before)
    assert paths.vcf_content_hash(source) != first
    # Once the file has been still for longer than a clock tick, its digest is read once and remembered.
    monkeypatch.setattr(paths.time, "time_ns", lambda: before.st_ctime_ns + 5_000_000_000)
    read = []
    monkeypatch.setattr(paths, "_file_sha256", lambda path: read.append(path) or "digest")
    assert [paths.vcf_content_hash(source), paths.vcf_content_hash(source)] == ["digest", "digest"] and len(read) == 1
