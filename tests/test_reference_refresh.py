"""Exercise the managed reference as a reader sees it before and after publication."""

import gzip
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pysam

from genomi.runtime.libraries import manager


@pytest.fixture(params=["reference-grch37", "reference-grch38"])
def reference(request, tmp_path):
    lib = request.param
    state = SimpleNamespace(fasta=b">chr1\nAAA\n", etag="v1", downloads=0)

    def download(url, path, **kwargs):
        state.downloads += 1
        path.write_bytes(gzip.compress(state.fasta))
        return {"etag": state.etag}

    def refresh(force=False):
        return manager.refresh(lib, root=tmp_path, force=force)

    state.path = tmp_path / manager.get(lib).targets[0]
    state.index = Path(f"{state.path}.fai")
    state.manifest = manager._manifest_path(state.path)
    state.refresh = refresh
    state.status = lambda: manager.status(lib, root=tmp_path)
    with (
        patch.object(manager.source_fetch, "head_validators", lambda *a, **kw: {"etag": state.etag}),
        patch.object(manager.source_fetch, "download", download),
    ):
        refresh()
        yield state


def assert_current(ref, bases, etag):
    assert ref.status()["installed"]
    assert manager.read_manifest(ref.manifest)["etag"] == etag
    assert ref.path.read_text().splitlines()[1] == bases
    with pysam.FastaFile(str(ref.path)) as reader:
        assert reader.fetch("chr1") == bases
        assert reader.lengths == [len(bases)]


def test_refresh_pins_one_generation_per_reader(reference):
    old_path = reference.status()["required_paths"][0]
    assert reference.refresh()["status"] == "up_to_date"
    assert reference.downloads == 1
    reference.fasta, reference.etag = b">chr1\nCCCCCC\n", "v2"
    assert reference.refresh()["status"] == "downloaded"
    assert_current(reference, "CCCCCC", "v2")
    with pysam.FastaFile(old_path) as reader:
        assert reader.fetch("chr1") == "AAA"
    assert reference.refresh()["status"] == "up_to_date"
    assert reference.downloads == 2


def test_failed_index_preserves_all_files_then_normal_retry_updates(reference):
    reference.fasta, reference.etag = b">chr1\nCCCCCC\n", "v2"
    with patch.object(manager.transforms, "write_fasta_index", side_effect=OSError), pytest.raises(OSError):
        reference.refresh(force=True)
    assert_current(reference, "AAA", "v1")
    reference.refresh()
    assert_current(reference, "CCCCCC", "v2")


def test_manifest_failure_keeps_the_prior_reference_available(reference):
    reference.fasta, reference.etag = b">chr1\nCCCCCC\n", "v2"
    with patch.object(manager, "write_manifest", side_effect=OSError), pytest.raises(OSError):
        reference.refresh(force=True)
    assert_current(reference, "AAA", "v1")


def test_invalid_reference_is_not_published(reference):
    reference.fasta, reference.etag = b"not a FASTA\n", "v2"
    with pytest.raises(ValueError):
        reference.refresh(force=True)
    assert_current(reference, "AAA", "v1")


def test_modified_reference_or_index_needs_repair(reference):
    reference.path.write_bytes(b">chr1\nCCCCCC\n")
    assert reference.status()["installed"] is False
    reference.refresh()
    assert_current(reference, "AAA", "v1")
    reference.index.write_text("chr1\t2\t6\t2\t3\n")
    assert reference.status()["installed"] is False
    reference.refresh()
    assert_current(reference, "AAA", "v1")


def test_two_refreshes_download_one_changed_release(reference):
    reference.fasta, reference.etag = b">chr1\nCCCCCC\n", "v2"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reference.refresh) for _ in range(2)]
        outcomes = [job.result()["status"] for job in futures]
    assert outcomes.count("downloaded") == 1
    assert reference.downloads == 2
    assert_current(reference, "CCCCCC", "v2")


def test_interrupted_switch_preserves_the_prior_release(reference, monkeypatch):
    original_replace = Path.replace

    def fail_switch(path, target):
        if Path(target).name.endswith(".current"):
            raise InterruptedError
        return original_replace(path, target)

    reference.fasta, reference.etag = b">chr1\nGGGGGGG\n", "v3"
    with monkeypatch.context() as ctx, pytest.raises(InterruptedError):
        ctx.setattr(Path, "replace", fail_switch)
        reference.refresh()
    assert_current(reference, "AAA", "v1")
    reference.refresh()
    assert_current(reference, "GGGGGGG", "v3")


def test_replace_ordinary_files_without_touching_other_assets(tmp_path):
    lib = "reference-grch38"
    path = tmp_path / manager.get(lib).targets[0]
    path.parent.mkdir(parents=True)
    neighbor = path.parent / "other.fa"
    neighbor.write_bytes(b"other")
    path.write_bytes(b">chr1\nAAA\n")
    index = Path(f"{path}.fai")
    index.write_text("chr1\t3\t6\t3\t4\n")
    manager.write_manifest(manager._manifest_path(path), {
        "source_url": manager.get(lib).source.urls[0], "library": lib, "output": str(path),
        "file": manager.file_metadata(path), "etag": "v1", "fai": str(index),
    })
    assert manager.status(lib, root=tmp_path)["installed"]
    index.write_text("chr1\t2\t6\t2\t3\n")
    assert manager.status(lib, root=tmp_path)["status"] == "invalid_install"

    def download(url, out, **kwargs):
        out.write_bytes(gzip.compress(b">chr1\nTTTT\n"))
        return {"etag": "v2"}

    with patch.object(manager.source_fetch, "download", download):
        manager.refresh(lib, root=tmp_path)
    assert manager.status(lib, root=tmp_path)["installed"]
    assert neighbor.read_bytes() == b"other"
    with pysam.FastaFile(str(path)) as reader:
        assert reader.fetch("chr1") == "TTTT"


@pytest.mark.parametrize("failed_name", ["hg38.fa", "hg38.fa.fai", "hg38.fa.genomi-manifest.json", ".hg38.fa.current"])
def test_partial_upgrade_keeps_the_installed_pair(tmp_path, failed_name, monkeypatch):
    library = "reference-grch38"
    fasta = tmp_path / manager.get(library).targets[0]
    fasta.parent.mkdir(parents=True)
    fasta.write_bytes(b">chr1\nAAA\n")
    index = Path(f"{fasta}.fai")
    index.write_text("chr1\t3\t6\t3\t4\n")
    replace = Path.replace

    def fail_once(path, target):
        if Path(target).name == failed_name and (failed_name != ".hg38.fa.current" or Path(target).is_symlink()):
            raise InterruptedError
        return replace(path, target)

    def download(url, out, **kwargs):
        out.write_bytes(gzip.compress(b">chr1\nTTTT\n"))
        return {"etag": "v2"}

    monkeypatch.setattr(manager.source_fetch, "download", download)
    with monkeypatch.context() as ctx, pytest.raises(InterruptedError):
        ctx.setattr(Path, "replace", fail_once)
        manager.refresh(library, root=tmp_path)
    installed = manager.status(library, root=tmp_path)
    assert installed["installed"]
    with pysam.FastaFile(installed["required_paths"][0]) as reader:
        assert reader.fetch("chr1") == "AAA"
    manager.refresh(library, root=tmp_path)
    with pysam.FastaFile(str(fasta)) as reader:
        assert reader.fetch("chr1") == "TTTT"


def test_context_reference_survives_later_refreshes_without_duplicate_genomes(reference):
    saved = Path(reference.status()["required_paths"][0])
    reference.etag = "v2"
    reference.refresh(force=True)
    repeated = Path(reference.status()["required_paths"][0])
    reference.fasta, reference.etag = b">chr1\nCCC\n", "v3"
    reference.refresh(force=True)
    assert_current(reference, "CCC", "v3")
    assert saved.samefile(repeated)
    with pysam.FastaFile(str(saved)) as reader:
        assert reader.fetch("chr1") == "AAA"
    reference.fasta, reference.etag = b">chr1\nTTTTTTTT\n", "v4"
    reference.refresh()
    assert_current(reference, "TTTTTTTT", "v4")
    with pysam.FastaFile(str(saved)) as reader:
        assert reader.fetch("chr1") == "AAA"


@pytest.mark.parametrize("legacy", [True, False])
def test_genotype_support_uses_one_reference_pair_during_publication(tmp_path, monkeypatch, legacy):
    from genomi.active_genome_index import genotype_resolver
    from genomi.operations import call_operation

    monkeypatch.setenv("GENOMI_HOME", str(tmp_path))
    monkeypatch.setenv("GENOMI_SESSION_ID", "reference-switch")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    block = tmp_path / "blocks.g.vcf"
    block.write_text(
        "##fileformat=VCFv4.2\n##reference=GRCh38\n"
        '##INFO=<ID=END,Number=1,Type=Integer,Description="End">\n'
        "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
        "1\t1\t.\tA\t<NON_REF>\t.\tPASS\tEND=4\tGT:DP:GQ\t0/0:35:50\n"
        "1\t5\trs5\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:42:99\n"
    )
    library = "reference-grch38"
    sequence = b">chr1\nAAAAA\n"

    def download(url, output, **kwargs):
        output.write_bytes(gzip.compress(sequence))
        return {}

    monkeypatch.setattr(manager.source_fetch, "download", download)
    if legacy:
        path = tmp_path / manager.get(library).targets[0]
        path.parent.mkdir(parents=True)
        path.write_bytes(sequence)
        pysam.faidx(str(path))
    else:
        path = Path(manager.refresh(library, force=True)["output"])
    result = call_operation("genomi.parse_source", {"source": str(block), "genome_build": "GRCh38", "parallel_workers": 1})
    assert result["status"] == "completed"
    query = {"chrom": "1", "pos": 3, "ref": "G", "alt": "T", "reference_fasta": str(path)}
    operation = "active_genome_index.classify_genotype_support"
    assert call_operation(operation, query)["site_observation"]["site_status"] == "reference_mismatch"
    # Under the old offsets, the new header and sequence would falsely read A and G.
    sequence = b">chr1 A\nGTCCC\n"
    read_index = genotype_resolver._read_fai

    def publish_after_index(*args):
        rows = read_index(*args)
        manager.refresh(library, force=True)
        return rows

    with patch.object(genotype_resolver, "_read_fai", publish_after_index):
        observed = call_operation(operation, query)
        assert observed["site_observation"]["site_status"] == "reference_mismatch"
    assert call_operation(operation, query)["site_observation"]["site_status"] == "reference_mismatch"
