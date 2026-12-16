"""Budget checks for synthetic sources before publication or irreversible changes."""

import gzip
from pathlib import Path
import sys
import zipfile

import pytest

from genomi.active_genome_index import _agi_schema, alignment
from genomi.active_genome_index.import_space import ImportSpace, SpaceLimit, check_workspace
from genomi.active_genome_index.source_intake import parse_source
from genomi.active_genome_index.source_intake.bundle_files import BundleFiles
from genomi.operations.registry.errors import OperationError
from tests.test_agi_extension import append, selected
from tests.test_agi_originals import publish
from tests.test_multi_intake import delivery


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_SESSION_ID", "space-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def test_direct_compressed_callset_honors_strict_limit_without_new_revision():
    calls, _, _ = delivery()
    source = Path("sample.vcf.gz")
    source.write_bytes(gzip.compress(Path(calls["path"]).read_bytes()))
    original = source.read_bytes()
    with pytest.raises(SpaceLimit) as blocked:
        parse_source(source, limit_workspace_to_input=True)
    assert blocked.value.details["input_bytes"] == len(original)
    assert blocked.value.details["workspace_bytes"] == 0
    assert source.read_bytes() == original
    assert list(Path("home").rglob("*.sqlite")) == []
    assert parse_source(source)["status"] == "completed"
    assert parse_source(source, limit_workspace_to_input=True)["status"] == "completed"


def test_new_schema_page_budget_uses_actual_page_size(tmp_path):
    path = tmp_path / "staged.sqlite"
    limit = 1 << 20
    with ImportSpace(tmp_path, limit, cap=True), _agi_schema._build_connection(path) as db:
        _agi_schema._reset_schema(db)
        size = db.execute("pragma page_size").fetchone()[0]
        maximum = db.execute("pragma max_page_count").fetchone()[0]
        assert size * maximum == limit
        db.execute("insert into metadata values ('pending', zeroblob(100000))")
        check_workspace(db)
        assert db.execute("pragma max_page_count").fetchone()[0] == maximum


def test_archive_partition_rejected_before_expansion(tmp_path):
    archive = tmp_path / "calls.genome.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("calls.genome/variants.parquet/chrom=1/data.parquet", bytes(65536))
    files = BundleFiles(archive, "calls.genome")
    with pytest.raises(SpaceLimit) as blocked, ImportSpace(tmp_path, archive.stat().st_size, cap=True):
        next(files.parquet(tmp_path))
    assert blocked.value.details["workspace_bytes"] == 0
    assert list(tmp_path.iterdir()) == [archive]


def test_append_budget_stops_before_copying_an_oversized_parent():
    calls, cn, _ = delivery()
    publish(calls["path"])
    snapshot = selected()
    with pytest.raises(OperationError) as blocked:
        append(snapshot, cn, limit_workspace_to_input=True)
    assert blocked.value.code == "insufficient_import_space"
    assert blocked.value.details["workspace_bytes"] == 0
    assert selected() == snapshot
    assert append(snapshot, cn)["status"] == "completed"


def test_caller_output_is_checked_before_each_write(tmp_path):
    target = tmp_path / "staged.vcf.gz"
    producer = [sys.executable, "-I", "-c", "print(1)"]
    caller = [sys.executable, "-I", "-c", "import sys; sys.stdin.read(); print('a' * 65536)",
              "--output", str(target)]
    with pytest.raises(SpaceLimit), ImportSpace(tmp_path, 1024, cap=True):
        alignment._stream_variant_calls(producer, caller)
    assert target.stat().st_size == 0
