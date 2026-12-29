"""An archive can identify one payload or one paired read delivery."""

import gzip
from io import BytesIO
import tarfile
import zipfile

import pytest

from genomi.active_genome_index.source_intake import detect_source
from genomi.active_genome_index.text_io import open_genomic_binary, select_archive_member
from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context
from tests.test_multi_intake import group, vcf


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "archive-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def _vcf(sample):
    return (
        "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        f"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\t{sample}\n"
        f"1\t100\trs100\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t{'0/0' if sample == 'A' else '1/1'}:40:50\n"
    ).encode()


def _parse(path):
    return call_operation("genomi.parse_source", {
        "source": str(path), "auto_reference_fasta": False, "parallel_workers": 1,
    })


@pytest.mark.parametrize("first,second", [
    ("A.vcf", "B.vcf"), ("B.vcf", "A.vcf"), ("A.vcf", "B.dat"),
    ("A.vcf", "manifest/B.vcf"), ("sample_R1.fq", "sample_R2.fq"),
    ("A.vcf", "README.txt"), ("A.vcf", "SampleSheet.csv"), ("A.vcf", "B.log"), ("A.vcf", "B.vcf.md5"),
    ("A.vcf", "__MACOSX/calls"), ("A.vcf", "._B.vcf"),
])
def test_competing_calls_cannot_register_an_index(tmp_path, first, second):
    path = tmp_path / "calls.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(first, _vcf(first[0]))
        archive.writestr(second, _vcf(second[0]) + (b"\n" if second.endswith(".dat") else b""))
    with pytest.raises(OperationError, match="ambiguous_genome_archive"):
        _parse(path)
    assert not context.load_registry().get("agis")
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        select_archive_member(path)
    with pytest.raises(ValueError, match="ambiguous_genome_archive"), open_genomic_binary(path):
        pass


def test_duplicate_tar_member_is_ambiguous(tmp_path):
    path = tmp_path / "calls.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for sample in "AB":
            info = tarfile.TarInfo("calls.vcf")
            info.size = len(_vcf(sample))
            archive.addfile(info, BytesIO(_vcf(sample)))
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        detect_source(path)


def test_unique_member_is_named_on_import_and_reuse(tmp_path):
    path = tmp_path / "calls.zip"
    member = "nested/calls.vcf.gz"
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("README.txt", member + ".tbi", member + ".csi", member + ".md5"):
            archive.writestr(name, b"extra" * 100)
        archive.writestr(member, gzip.compress(_vcf("B")))
    assert select_archive_member(path) == member
    for status in ("completed", "cached"):
        result = _parse(path)
        assert result["source_member"] == member
        assert result["steps"][0]["result"]["status"] == status
        assert context.active_agi_record()["agi_source_member"] == member


@pytest.mark.parametrize("second", [
    "B.genome", "B.vcf", "A.genome/secondary.dat", "A.genome/README.txt", "B.log", "./A.genome/manifest.json",
    "A.genome/subjects.parquet", "A.genome/__MACOSX/hidden.parquet", "A.genome/variants.parquet/extra.parquet",
])
def test_dedicated_bundle_cannot_hide_competing_calls(tmp_path, second):
    path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("A.genome", second):
            if not name.endswith(".genome"):
                archive.writestr(name, _vcf("B"))
            else:
                archive.writestr(f"{name}/manifest.json", '{"genome_build":"GRCh38"}')
                archive.writestr(f"{name}/schema.json", "{}")
                archive.writestr(f"{name}/variants.parquet/chrom=1/part.parquet", b"parquet")
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        detect_source(path)


def test_group_receipt_identifies_the_archive_member_on_reuse(tmp_path):
    path = tmp_path / "calls.zip"
    member = "nested/calls.vcf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("README.txt", "description")
        archive.writestr(member, _vcf("B"))
    _parse(path)
    event = vcf(tmp_path / "events.vcf", "1 70 sv A <DEL> . PASS END=78;SVTYPE=DEL GT 0/1", sample="B")
    source = group({"path": str(path)}, event)
    for status in ("completed", "cached"):
        result = call_operation("genomi.parse_source", {"source": source})
        assert result["steps"][0]["result"]["status"] == status
        archived, = [row for row in result["members"] if row["role"] == "small_calls"]
        assert archived["source_member"] == member


@pytest.mark.parametrize("second,payload", [
    ("B.vcf.md5", gzip.compress(_vcf("B"))),
    ("B.bai", gzip.compress(b"BAM\x01more")),
    ("SampleSheet.csv", b"RSID,CHROMOSOME,POSITION,RESULT\nrs100,1,100,AA\n"),
    ("meta.json", b"@fragment\nACGT\n+\nFFFF\n"),
])
def test_content_inside_typed_tar_sidecars_still_counts(tmp_path, second, payload):
    path = tmp_path / "delivery.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, contents in (("./A.vcf", _vcf("A")), ("./" + second, payload)):
            info = tarfile.TarInfo(name)
            info.size = len(contents)
            archive.addfile(info, BytesIO(contents))
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        detect_source(path)
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        select_archive_member(path)
    with pytest.raises(ValueError, match="ambiguous_genome_archive"), open_genomic_binary(path):
        pass


def test_single_payload_uses_content_when_misnamed_alongside_real_sidecars(tmp_path):
    path = tmp_path / "delivery.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("README.txt", gzip.compress(_vcf("B")))
        archive.writestr("SampleSheet.csv", "sample,read_index\nB,43\n")
        archive.writestr("bundle.json", '{"long":"' + "x" * 200_000 + '"}')
        archive.writestr("index.tbi", gzip.compress(b"TBI\x01more"))
    assert detect_source(path).member_name == select_archive_member(path) == "README.txt"
    assert _parse(path)["source_member"] == "README.txt"


def test_duplicate_sidecar_path_cannot_hide_genomic_payload(tmp_path):
    path = tmp_path / "delivery.tar"
    with tarfile.open(path, "w") as archive:
        for name, contents in (("A.vcf", _vcf("A")), ("B.log", _vcf("B")), ("B.log", b"report")):
            info = tarfile.TarInfo(name)
            info.size = len(contents)
            archive.addfile(info, BytesIO(contents))
    with pytest.raises(ValueError, match="ambiguous_genome_archive"):
        detect_source(path)
