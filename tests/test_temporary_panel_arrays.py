"""Read whole or selected panel data without a Python object or an installed client."""

import csv
import hashlib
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
        original = panel.batches
        attempts = 0

        def changed(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                when = source.stat().st_mtime_ns + 2000000000
                os.utime(source, ns=(when, when))
            return original(*args, **kwargs)

        monkeypatch.setattr(panel, "batches", changed)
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
