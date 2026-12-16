"""Synthetic autosomal panel for early FASTQ intake and its abstention boundary."""

import gzip
from pathlib import Path
from random import Random
import zipfile

import pysam
import pytest

from genomi.active_genome_index.source_intake import parse_source
from genomi.active_genome_index.source_intake.fastq_preflight import preflight_fastq
from genomi.active_genome_index.source_intake.sample_identity import SampleEvidence
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.test_agi_originals import publish
from tests.test_multi_intake import group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "preflight")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def _fixture(*, mismatch, duplicated=False, low_quality=False, nearby=False, limit=220):
    random = Random(25)
    reference = Path("synthetic.fa")
    records, fingerprint = [], {}
    reads = [[], []]
    complement = str.maketrans("ACGT", "TGCA")
    with reference.open("w") as fasta:
        for chrom in range(1, 23):
            sequence = "".join(random.choices("ACGT", k=1200))
            fasta.write(f">chr{chrom}\n{sequence}\n")
            if duplicated:
                fasta.write(f">copy{chrom}\n{sequence.translate(complement)[::-1]}\n")
            for pos in range(100, 1100, 100):
                ref = sequence[pos - 1]
                alt = ref.translate(complement)
                records.append(f"{chrom} {pos} . {ref} {alt} 90 PASS . GT:DP:GQ 1/1:30:60")
                fingerprint[str(chrom), pos] = alt * 2
                if len(fingerprint) > limit:
                    continue
                bases = list(sequence[pos - 41:pos + 40])
                if not mismatch:
                    bases[40] = alt
                if nearby:
                    bases[30] = bases[30].translate(complement)
                read = "".join(bases)
                quality = ("!" if low_quality else "I") * len(read)
                for end, seq in enumerate([read, read.translate(complement)[::-1]], 1):
                    reads[end - 1].append(f"@read{len(fingerprint)}/{end}\n{seq}\n+\n{quality}\n")
    pysam.faidx(str(reference))
    pair = [Path(f"synthetic.{i}.fq.gz") for i in (1, 2)]
    for path, rows in zip(pair, reads, strict=True):
        path.write_bytes(gzip.compress("".join(rows).encode()))
    return pair, reference, fingerprint, records


@pytest.mark.parametrize("archive", [False, True])
def test_unrelated_reads_rejected_before_alignment_even_when_confirmed(monkeypatch, archive):
    pair, reference, _, records = _fixture(mismatch=True)
    calls = vcf("sample.vcf", *records)
    members = [{"path": str(p.resolve()), "role": f"reads_{i}"} for i, p in enumerate(pair, 1)]

    if archive:
        bundle = Path("paired.zip")
        with zipfile.ZipFile(bundle, "w") as z:
            for member in pair:
                z.write(member, "files/" + member.name)
        members = [{"path": str(bundle.resolve())}]

    def unexpected_alignment(*args, **kwargs):
        pytest.fail("contradictory reads reached the aligner")

    monkeypatch.setattr(
        "genomi.active_genome_index.source_intake.multi_alignment.align_fastq_to_bam", unexpected_alignment,
    )
    with pytest.raises(ValueError, match="sample_fingerprint_mismatch"):
        parse_source(group(*members, calls, confirmed=True), reference_fasta=reference)


def test_offline_base_mismatch_stops_append_without_replacing_the_selected_index(monkeypatch):
    pair, reference, _, records = _fixture(mismatch=True)
    calls = Path(vcf("base.vcf", *records)["path"])
    publish(str(calls))
    before = context.active_agi_record()["agi_snapshot_id"]
    calls.unlink()
    members = [{"path": str(p.resolve()), "role": f"reads_{i}"} for i, p in enumerate(pair, 1)]
    monkeypatch.setattr(
        "genomi.active_genome_index.source_intake.multi_alignment.align_fastq_to_bam",
        lambda *a, **kw: pytest.fail("contradictory reads reached the aligner"),
    )
    with pytest.raises(OperationError) as exc:
        publish({**group(*members), "base_agi_snapshot_id": before}, reference_fasta=str(reference.resolve()))
    assert exc.value.details["reason"] == "sample_fingerprint_mismatch"
    assert context.active_agi_record()["agi_snapshot_id"] == before
    assert all(p.is_file() for p in pair)


@pytest.mark.parametrize("options", [
    {"mismatch": False},
    {"mismatch": True, "duplicated": True},
    {"mismatch": True, "low_quality": True},
    {"mismatch": True, "nearby": True},
    {"mismatch": True, "limit": 60},
])
def test_sparse_and_ambiguous_reads_defer_to_full_validation(monkeypatch, options):
    pair, reference, _, records = _fixture(**options)
    calls = vcf("synthetic.vcf", *records)
    members = [{"path": str(p.resolve()), "role": f"reads_{i}"} for i, p in enumerate(pair, 1)]

    def full_validation(*args, **kwargs):
        raise RuntimeError("full intake required")

    monkeypatch.setattr(
        "genomi.active_genome_index.source_intake.multi_alignment.align_fastq_to_bam", full_validation,
    )
    with pytest.raises(RuntimeError, match="full intake required"):
        parse_source(group(calls, *members), reference_fasta=reference)


def test_partial_and_heterozygous_entries_cannot_reject_a_sample():
    pair, reference, fingerprint, _ = _fixture(mismatch=True)
    for genotype in ("A", "AT", "A."):
        evidence = SampleEvidence("test", "small_calls", {key: genotype for key in fingerprint})
        assert preflight_fastq(*pair, reference, [evidence]) is None
