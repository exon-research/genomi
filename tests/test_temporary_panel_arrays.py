"""Read whole or selected panel data without a Python object or an installed client."""

import csv
import hashlib
import itertools
import json
import os
import stat

import numpy as np
import pytest

from genomi import GenotypePanel
from tests.test_callsets import indexed


@pytest.fixture(params=[True, False])
def source(tmp_path, request):
    return indexed(
        tmp_path,
        "input",
        [
            "chr2 7 a A T . PASS AN=6 GT 0|1 0/0 1|1",
            "chr2 7 b A G,C 14 q5 AF=.1,.2 GT:PS:FT 2|1:1:q10 .:.:. 0|2:3:PASS",
            "chr2 8 c A . . . . GT ./. 0 0/0",
            "chr2 9 d C <DEL> . PASS END=17 DP 33 22 11",
            "chr2 11 e G <NON_REF>,A . PASS . GT 0|1 1|. 2/2",
            "chr2 12 m G A . PASS . GT .|1 1/1 0/1",
            "MT 1 f C T . PASS . GT 0 0 1",
            "MT 3 g C T . PASS . GT:DP 0|1/1:13 0 1",
        ],
        names=("α", "other", "z"),
        csi=request.param,
    )


def read(path, name):
    return np.load(path / f"{name}.npy", mmap_mode="r", allow_pickle=False)


def rows(path, name):
    with (path / f"{name}.tsv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


@pytest.mark.parametrize("size", [1, 3, 100])
def test_external_consumer_matches_batched_sites_and_alleles(tmp_path, source, size):
    with GenotypePanel(source, genome_build="GRCh38", samples=["z", "α"]) as panel:
        with panel.arrays(workspace=tmp_path, batch_size=size) as path:
            assert path.parent == tmp_path
            assert stat.S_IMODE(path.stat().st_mode) == 0o700
            receipt = json.loads((path / "manifest.json").read_text())
            assert receipt["selection"]["genome_build"] == "GRCh38"
            assert receipt["records"] == 8 and receipt["samples"] == 2
            assert receipt["alleles"] == 9
            for name, obj in receipt["files"].items():
                f = path / name
                assert f.stat().st_size == obj["bytes"]
                assert hashlib.sha256(f.read_bytes()).hexdigest() == obj["sha256"]
                assert stat.S_IMODE(f.stat().st_mode) == 0o600
            assert [r["sample"] for r in rows(path, "samples")] == ["z", "α"]
            sites = rows(path, "records")
            assert [r["id"] for r in sites] == list("abcdemfg")
            assert sites[0]["info"] == "AN=6" and sites[1]["filter"] == "q5"
            assert rows(path, "format") == [
                {"record": "1", "0": "0|2:3:PASS", "1": "2|1:1:q10"},
                {"record": "3", "0": "11", "1": "33"},
                {"record": "7", "0": "1", "1": "0|1/1:13"},
            ]
            gt, phase, called, dosage = [
                read(path, k) for k in ("gt", "phase", "called", "dosage")
            ]
            assert gt.dtype == np.int8 and gt.shape == phase.shape == (8, 2, 3)
            assert not gt.flags.writeable
            assert gt[6].tolist() == [[1, -2, -2], [0, -2, -2]]
            assert gt[3].tolist() == [[-2] * 3, [-2] * 3]
            assert phase[-1, 1].tolist() == [-1, 1, 0]
            assert called[4].tolist() == [True, False]
            assert called[5].tolist() == [True, False]
            np.testing.assert_equal(dosage[:3], [[2, 1], [0, 1], [1, 1]])
            encoded = rows(path, "alleles")
            assert [x["record"] for x in encoded] == [
                "0",
                "1",
                "1",
                "3",
                "4",
                "4",
                "5",
                "6",
                "7",
            ]
            assert [x["alt"] for x in encoded] == [
                "T",
                "G",
                "C",
                "<DEL>",
                "<NON_REF>",
                "A",
                "A",
                "T",
                "T",
            ]
            per_site = list(panel.batches(batch_size=1))
            for i, x in enumerate(encoded):
                batch = per_site[int(x["record"])]
                np.testing.assert_equal(dosage[i], batch.dosage(int(x["alt_index"]))[0])
            del gt, phase, called, dosage
        assert not path.exists()


def test_numeric_promotion_and_alias_bounds(tmp_path):
    alt = ",".join(f"<X{n}>" for n in range(260))
    f = indexed(
        tmp_path,
        "wide",
        [
            "1 4 q G A . PASS . GT 0/1",
            f"1 8 x C {alt} . PASS . GT |260/128",
            "1 10 g G T . PASS . GT 0|0",
        ],
    )
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        with panel.arrays(
            "chr1", np.int64(4), np.int64(8), workspace=tmp_path, batch_size=1
        ) as path:
            g = read(path, "gt")
            assert g.dtype == np.dtype("<i2")
            assert g.tolist() == [[[0, 1]], [[260, 128]]]
            a = read(path, "dosage")
            assert a.shape == (261, 1)
            assert np.flatnonzero(a[:, 0]).tolist() == [0, 128, 260]
            del g, a
        with panel.arrays("Y", workspace=tmp_path) as path:
            assert read(path, "gt").shape == (0, 1, 1)
            assert read(path, "dosage").shape == (0, 1)
            assert not rows(path, "records")


def test_failures_leave_no_data_and_preserve_caller_files(source, tmp_path):
    scratch = tmp_path / "work"
    scratch.mkdir()
    keep = scratch / "keep"
    keep.write_bytes(b"prior")
    with GenotypePanel(source, genome_build="GRCh38", samples=["z", "α"]) as panel:
        for limit in (0, True, "1000", 32, 512, 1700):
            with pytest.raises(ValueError, match="max_bytes"):
                with panel.arrays(workspace=scratch, max_bytes=limit):
                    pytest.fail("Exceeded an explicit byte budget")
            assert list(scratch.iterdir()) == [keep]
        with pytest.raises(RuntimeError, match="consumer"):
            with panel.arrays(workspace=scratch) as data:
                assert (data / "gt.npy").is_file()
                raise RuntimeError("consumer failed")
        assert list(scratch.iterdir()) == [keep] and keep.read_bytes() == b"prior"


def test_source_change_between_scans_prevents_exposure(source, tmp_path, monkeypatch):
    with GenotypePanel(source, genome_build="GRCh38", samples=["z", "α"]) as panel:
        original = panel._batches
        attempts = 0

        def changed(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                when = source.stat().st_mtime_ns + 2000000000
                os.utime(source, ns=(when, when))
            return original(*args, **kwargs)

        monkeypatch.setattr(panel, "_batches", changed)
        with pytest.raises(ValueError, match="changed"):
            with panel.arrays(workspace=tmp_path):
                pytest.fail("Published after a change")
        assert not list(tmp_path.glob("genomi-*"))


def test_directory_cap_includes_headers_and_manifest(tmp_path):
    f = indexed(tmp_path, "calls", ["1 30 . A T 60 PASS . GT 1/1"])
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        with panel.arrays(workspace=tmp_path) as path:
            size = sum(f.stat().st_size for f in path.iterdir())
        with panel.arrays(workspace=tmp_path, max_bytes=size) as path:
            assert read(path, "dosage").tolist() == [[2]]
        with pytest.raises(ValueError, match="max_bytes"):
            with panel.arrays(workspace=tmp_path, max_bytes=size - 1):
                pytest.fail("Published an incomplete manifest")
        assert not list(tmp_path.glob("genomi-*"))


def test_mixed_contig_aliases_match_scan_order(tmp_path):
    f = indexed(
        tmp_path,
        "aliases",
        ["chr1 1 x C A . PASS . GT 0/0", "1 1 y C G . PASS . GT 0/1"],
    )
    with GenotypePanel(f, genome_build="GRCh38") as panel:
        with panel.arrays(1, workspace=tmp_path) as p:
            assert (
                [r["chrom"] for r in rows(p, "records")]
                == [b.chrom for b in panel.batches(1)]
                == ["1", "chr1"]
            )
            assert read(p, "dosage").tolist() == [[1], [0]]


def test_all_nonempty_matrix_projections_preserve_evidence(source, tmp_path):
    with GenotypePanel(source, genome_build="GRCh38", samples=["z", "α"]) as panel:
        with panel.arrays(workspace=tmp_path, batch_size=3) as full:
            reference = json.loads((full / "manifest.json").read_text())
            names = ("gt", "phase", "called", "dosage")
            assert set(reference["axes"]) == set(names)
            for size in range(1, len(names) + 1):
                for group in itertools.combinations(reversed(names), size):
                    with panel.arrays(
                        workspace=tmp_path, batch_size=1, matrices=group
                    ) as path:
                        manifest = json.loads((path / "manifest.json").read_text())
                        assert set(manifest["axes"]) == set(group)
                        if "phase" in group and "gt" not in group:
                            assert "records.tsv" in manifest["axes"]["phase"]
                        expected = {
                            key: entry
                            for key, entry in reference["files"].items()
                            if key.endswith(".tsv") or key[:-4] in group
                        }
                        assert manifest["files"] == expected
                        assert {f.name for f in path.iterdir()} == {
                            *expected,
                            "manifest.json",
                        }
                        for file in expected:
                            assert (path / file).read_bytes() == (
                                full / file
                            ).read_bytes()
                        for field in (
                            "selection",
                            "samples",
                            "alleles",
                            "records",
                            "scope",
                        ):
                            assert manifest[field] == reference[field]
                    assert not path.exists()


def test_matrix_names_checked_before_reading_any_calls(source, tmp_path, monkeypatch):
    with GenotypePanel(source, genome_build="GRCh38") as panel:
        monkeypatch.setattr(panel, "_batches", lambda *a, **k: pytest.fail("read"))
        for value in (
            [],
            "gt",
            b"gt",
            [["gt"]],
            [None],
            ["gt", "gt"],
            ["gt", "dp"],
            ["../gt"],
            ["GT"],
            {"gt": 1},
        ):
            with pytest.raises(ValueError, match="matri"):
                with panel.arrays(workspace=tmp_path, matrices=value):
                    pytest.fail("Published invalid data")
        assert not list(tmp_path.glob("genomi-*"))


def test_projected_budget_omits_unrequested_writes_and_computation(
    source, tmp_path, monkeypatch
):
    from genomi.active_genome_index import panel_arrays

    with GenotypePanel(source, genome_build="GRCh38") as panel:
        with panel.arrays(workspace=tmp_path, matrices=["gt"]) as path:
            size = sum(f.stat().st_size for f in path.iterdir())
        with pytest.raises(ValueError, match="max_bytes"):
            with panel.arrays(workspace=tmp_path, max_bytes=size):
                pytest.fail("All arrays cannot fit inside a single array budget")
        monkeypatch.setattr(panel_arrays, "_dosages", lambda *a: pytest.fail("dosage"))
        with panel.arrays(workspace=tmp_path, matrices=["gt"], max_bytes=size) as path:
            assert read(path, "gt").shape == (8, 3, 3)
        with pytest.raises(ValueError, match="max_bytes"):
            with panel.arrays(workspace=tmp_path, matrices=["gt"], max_bytes=size - 1):
                pytest.fail("Incomplete manifest")
        assert not list(tmp_path.glob("genomi-*"))


def test_projection_does_not_hide_changed_row_count(tmp_path, monkeypatch):
    f = indexed(tmp_path, "mono", ["1 1 . T . 42 PASS . GT 0/0"])
    with GenotypePanel(f, genome_build="GRCh38") as panel:

        def scans(*args, **kwargs):
            yield from next(streams)

        streams = iter((list(panel.batches()), []))
        monkeypatch.setattr(panel, "_batches", scans)
        with pytest.raises(ValueError, match="dimensions"):
            with panel.arrays(workspace=tmp_path, matrices=["dosage"]):
                pytest.fail("Missing record")
        assert not list(tmp_path.glob("genomi-*"))


def test_empty_projection_keeps_declared_axes_and_samples(source, tmp_path):
    with GenotypePanel(source, genome_build="GRCh38", samples=["z", "α"]) as panel:
        with panel.arrays(
            "2", 100, 200, workspace=tmp_path, matrices=["phase", "dosage"]
        ) as path:
            assert [row["sample"] for row in rows(path, "samples")] == ["z", "α"]
            assert not rows(path, "records") and not rows(path, "alleles")
            assert read(path, "phase").shape == (0, 2, 1)
            assert read(path, "dosage").shape == (0, 2)
            assert not (path / "gt.npy").exists()
        assert not path.exists()


def test_projected_gt_still_checks_alternative_count(tmp_path, monkeypatch):
    f = indexed(tmp_path, "one", ["1 1 . T C 42 PASS . GT 0/1"])
    g = indexed(tmp_path, "two", ["1 1 . T C,G 42 PASS . GT 0/1"])
    with (
        GenotypePanel(f, genome_build="GRCh38") as first,
        GenotypePanel(g, genome_build="GRCh38") as second,
    ):
        streams = iter([list(first.batches()), list(second.batches())])
        monkeypatch.setattr(first, "_batches", lambda *a, **k: next(streams))
        with pytest.raises(ValueError, match="dimensions"):
            with first.arrays(workspace=tmp_path, matrices=["gt"]):
                pytest.fail("Alternate count changed between scans")
        assert not list(tmp_path.glob("genomi-*"))
