"""Round-trip phase from a combined index through standard and matcher VCFs."""

from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from genomi import project_haplotypes
from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.active_genome_index.export import export_variants
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.record_queries import query_records
from genomi.active_genome_index.sample_fields import parse_sample
from genomi.operations import call_operation
from tests.pharmcat_test_support import _REAL_JAVA_RUNTIME_AVAILABLE, _REAL_PHARMCAT_JAR
from tests.test_agi_append_review import _append, _parse, isolated as isolated
from tests.test_agi_member_phase import _calls
from tests.test_multi_intake import group, vcf


def _records(path):
    return [
        parse_sample(*line.split("\t")[8:])
        for line in path.read_text().splitlines() if not line.startswith("#")
    ]


def _pairs(index):
    reader = open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)
    (window,) = query_records(reader, ["1:10-13"], None)["regions"]
    return project_haplotypes(window, "AAAA").pairs


@pytest.mark.parametrize("primary,other,count", [
    ("implicit", "implicit", 2), ("integer", "integer", 2), ("text", "text", 2),
    ("named", "named", 2), ("integer", "text", 4), ("text", "integer", 4),
])
def test_round_trip_preserves_exactly_the_supported_pairs(primary, other, count):
    def pair(name, kind, pos):
        left, right = {
            "integer": ("007", "7"),
            "text": ("007", "7") if primary != other else ("group", "group"),
            "named": ("folder/block,.", "b,folder/block"),
            "implicit": ("", ""),
        }[kind]
        return _calls(name, kind, (pos, "A", "C", "0|1", left), (pos + 2, "A", "G", "0|1", right))

    parent = _parse(pair("first.vcf", primary, 10)["path"])
    index = _parse(_append(parent, pair("second.vcf", other, 11)))["agi_path"]
    Path("first.vcf").unlink()
    Path("second.vcf").unlink()
    expected = _pairs(index)
    assert len(expected) == count
    path = Path("export.vcf")
    export_variants(index, path)
    assert [(r["GT"], r["DP"], r["GQ"]) for r in _records(path)] == [("0|1", "30", "80")] * 4
    create_active_genome_index(path, "export.sqlite", parallel_workers=1)
    assert _pairs("export.sqlite") == expected


def test_scalar_projection_is_cached_separately_and_retains_each_supplement():
    members = [
        _calls(f"part-{i}.vcf", "named", (10 + i, "A", "C", "0|1"), (13 + i, "A", "G", "1|0"))
        for i in range(3)
    ]
    index = _parse(group(*members))["agi_path"]
    path = Path("export.vcf")
    export_variants(index, path)
    labels = [row["PSL"] for row in _records(path)]
    assert len(set(labels)) == 3 and labels[:3] == labels[3:]
    assert all(token.isdecimal() for label in labels for token in label.split(","))
    export_variants(index, path, combined_phase_as_ps=True)
    records = _records(path)
    ids = [int(r["PS"]) for r in records]
    assert len(set(ids)) == 3 and ids[:3] == ids[3:]
    assert [r["GT"] for r in records] == ["0|1"] * 3 + ["1|0"] * 3
    assert export_variants(index, path, combined_phase_as_ps=True)["status"] == "cached"
    result = export_variants(index, path)
    assert [r["PSL"] for r in _records(path)] == labels
    manifest = Path(result["manifest_path"])
    data = json.loads(manifest.read_text())
    data["writer_version"] = "export-variants-v3-sample-filters"
    manifest.write_text(json.dumps(data))
    assert export_variants(index, path)["status"] == "completed"


def test_missing_or_unverifiable_phase_keeps_the_observed_alleles_and_quality():
    base = _calls("base.vcf", "integer", (10, "A", "C", "0|1", "0"))
    extra = vcf(
        "extra.vcf",
        "1 11 . A C . PASS . GT:DP |0|1:30",
        "1 12 . A C . PASS . GT:DP:PS 0|1:30:0",
        "1 13 . A C . PASS . GT:DP:PS 1|0:30:.",
        "1 14 . A C . PASS . GT:DP:PS 0|1:30",
        "1 15 . A C . PASS . GT:DP:PSL:PSO |1|0:30:a,b:1,2",
        "1 16 . A C . PASS . GT:DP:PSL 0|1:30:a,a",
        "1 17 . A C . PASS . GT:DP:PS |1|0|1:30:2147483648",
        "1 19 . A C . PASS . GT:DP /0/1:30",
    )
    invalid = _calls("invalid.vcf", "invalid", (18, "A", "C", "0|1"))
    index = _parse(_append(_parse(base["path"]), extra, invalid))["agi_path"]
    for scalar in [False, True]:
        path = Path("export.vcf")
        export_variants(index, path, combined_phase_as_ps=scalar)
        rows = _records(path)
        assert len({r["PS"] for r in rows[:3]}) == 3
        assert rows[1]["GT"] == ("0|1" if scalar else "|0|1")
        assert rows[-1]["GT"] == ("0/1" if scalar else "/0/1")
        assert [r["GT"] for r in rows[3:-1]] == ["1/0", "0/1", "1/0", "0/1", "1/0/1", "0/1"]
        assert [r["DP"] for r in rows] == ["30"] * 10

    # Supplements in earlier indexes can lack a retained phase identity.
    shutil.copyfile(index, "unknown.sqlite")
    with closing(sqlite3.connect("unknown.sqlite")) as db:
        db.execute("delete from metadata where key='agi_phase_ranges'")
        db.commit()
    export_variants("unknown.sqlite", path)
    assert [r["GT"] for r in _records(path)[:3]] == ["0|1", "0/1", "0/1"]


def test_standalone_vcf_preserves_phase_annotations_verbatim():
    entry = _calls("one.vcf", "text", (10, "A", "C", "0|1", "007"), (11, "A", "T", "0|1", "7"))
    index = _parse(entry["path"])["agi_path"]
    source = Path(entry["path"])
    expected = _records(source)
    source.unlink()
    for scalar in [False, True]:
        path = Path("single.vcf")
        export_variants(index, path, combined_phase_as_ps=scalar)
        assert _records(path) == expected
        assert '##FORMAT=<ID=PS,Number=1,Type=String,Description="Phase">' in path.read_text().splitlines()


@pytest.mark.skipif(not (_REAL_PHARMCAT_JAR and _REAL_JAVA_RUNTIME_AVAILABLE), reason="Needs local PharmCAT and Java")
def test_pharmcat_observes_independent_blocks_for_named_copies(tmp_path):
    # The matcher reads PS but treats rows with PSL alone as implicitly linked.
    members = []
    for pos, rsid in [(94780653, "rs4986893"), (94781859, "rs4244285")]:
        path = tmp_path / f"{rsid}.vcf"
        path.write_text(
            "##fileformat=VCFv4.5\n##reference=GRCh38\n##contig=<ID=chr10,length=133797422>\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            '##FORMAT=<ID=PSL,Number=.,Type=String,Description="Phase sets">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tsynthetic\n"
            f"chr10\t{pos}\t{rsid}\tG\tA\t.\tPASS\t.\tGT:PSL\t|0|1:a,b\n"
        )
        members.append({"path": str(path)})
    _parse(group(*members))
    for entry in members:
        Path(entry["path"]).unlink()
    out = tmp_path / "out"
    result = call_operation("pharmacogenomics.run_pharmcat", {
        "mode": "jar", "pharmcat_jar": _REAL_PHARMCAT_JAR, "output_dir": str(out),
        "base_filename": "trial", "probe_version": False,
    })
    assert result["status"] == "completed"
    records = _records(out / "trial.pharmcat-input.vcf")
    assert len({r["PS"] for r in records}) == 2
    assert [r["GT"] for r in records] == ["0|1", "0|1"]
    raw = json.loads((out / "trial.match.json").read_text())
    match = next(g["matchData"] for g in raw["results"] if g["gene"] == "CYP2C19")
    assert sorted(match["phaseSets"].values()) == [[94780653], [94781859]]
    assert match["effectivelyPhased"] is False
