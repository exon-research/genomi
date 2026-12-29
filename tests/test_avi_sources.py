"""Real-format tiny public fixtures for offline downloads, matching and Atlas dispatch."""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pysam

from genomi.capabilities.variant.effect_prediction import atlas_api, avi_source
from genomi.interfaces.cli import build_parser
from genomi.operations import OperationError, call_operation
from genomi.runtime.libraries import avi_transfer, manager, registry
from tests.support.runtime.genomi import GenomiRuntimeTestCase

FETCH = "variant.fetch_effect_predictions"
TSV = b"#CHROM\tPOS\tREF\tALT\traw_score\tPHRED\nchr1\t10001\tT\tA\t-0.03868\t1.06466\n"
VCF = b"""##fileformat=VCFv4.2
##reference=GRCh38
##INFO=<ID=raw,Number=A,Type=Float,Description="AVI raw">
##INFO=<ID=phred,Number=A,Type=Float,Description="AVI phred">
#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO
1\t10001\t.\tT\tG,A,C\t.\t.\traw=-0.0372,-0.03868,-0.032;phred=1.11839,1.06466,1.3114
"""
TARGET = {"chrom": "1", "pos": 10001, "ref": "T", "alt": "A"}


def indexed(root, data, *, vcf=False):
    path = root / ("scores.vcf" if vcf else "scores.tsv")
    path.write_bytes(data)
    args = {"preset": "vcf"} if vcf else {"seq_col": 0, "start_col": 1, "end_col": 1}
    path = Path(pysam.tabix_index(str(path), **args))
    return path, Path(str(path) + ".tbi")


def fake_remote(data):
    def open_range(request, timeout):
        start, end = map(int, request.get_header("Range")[6:].split("-"))
        part = data[start : end + 1]
        response = io.BytesIO(part)
        response.headers = Message()
        response.headers["Content-Range"] = f"bytes {start}-{start + len(part) - 1}/{len(data)}"
        response.status = 206
        response.geturl = lambda: request.full_url
        return response

    return patch("urllib.request.urlopen", side_effect=open_range)


class AviDownloads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def install(self, **params):
        return manager.refresh(registry.AVI_ID, root=self.root, force=True, **params)

    def test_official_range_zip_and_offline_tabix(self):
        files = indexed(self.root, TSV)
        for compression in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w", compression=compression) as z:
                for file in files:
                    with z.open("nested/" + file.name, "w", force_zip64=True) as dst:
                        dst.write(file.read_bytes())
            with fake_remote(stream.getvalue()):
                result = self.install(alphagenome_avi_source="official")
            dest = Path(result["output"])
            self.assertEqual(dest.read_bytes(), files[0].read_bytes())
            self.assertEqual(result["sha256"], hashlib.sha256(files[0].read_bytes()).hexdigest())
            self.assertTrue(manager.status(registry.AVI_ID, root=self.root)["installed"])
            rows = avi_source.lookup_avi_alleles(dest, [("chr1", 10001, "T", "A")])
            self.assertEqual(next(iter(rows.values())).phred, 1.06466)

    def test_partial_file_resumes_at_saved_offset_and_verifies_entire_content(self):
        data = b"0123456789"
        path = self.root / "scores.part"
        path.write_bytes(data[:4])
        with fake_remote(data) as get, avi_transfer.RemoteFile("https://example.org/scores") as remote:
            avi_transfer.transfer(remote, path, len(data), checksum=hashlib.sha256(data).hexdigest(), resume=True)
            self.assertEqual(get.call_args.args[0].get_header("Range"), "bytes=4-9")
        self.assertEqual(path.read_bytes(), data)

    def test_ranges_resume_in_order_and_retry_transient_errors(self):
        data = bytes(range(100))
        dest = self.root / "prefix"
        dest.write_bytes(data[:13])
        with fake_remote(data) as get, patch.object(avi_transfer, "_RANGE", 10), patch("time.sleep") as sleep:
            original = get.side_effect

            def flaky(request, timeout):
                if get.call_count <= 3:
                    raise ConnectionResetError()
                return original(request, timeout)

            get.side_effect = flaky
            with avi_transfer.RemoteFile("https://example.org/avi") as stream:
                avi_transfer.transfer(stream, dest, len(data), checksum=hashlib.sha256(data).hexdigest(), resume=True)
            self.assertEqual([item.args[0] for item in sleep.call_args_list], [1, 2, 4])
            ranges = {call.args[0].get_header("Range") for call in get.call_args_list}
            self.assertTrue({"bytes=13-22", "bytes=93-99"} <= ranges)
        self.assertEqual(dest.read_bytes(), data)

    def test_mirror_checks_both_digests_and_reads_alt_order(self):
        data = tuple(file.read_bytes() for file in indexed(self.root, VCF, vcf=True))
        checks = tuple((suffix, len(b), hashlib.sha256(b).hexdigest()) for suffix, b in zip(("", ".tbi"), data))
        with (
            patch.object(registry, "AVI_MIRROR_FILES", checks),
            patch.object(
                avi_transfer, "RemoteFile", side_effect=lambda url: _memory_file(data[int(url.endswith(".tbi"))])
            ),
        ):
            result = self.install(alphagenome_avi_source="huggingface")
            self.assertEqual(result["format"], "vcf")
            self.assertEqual(result["version"], registry.AVI_MIRROR_RELEASE)
            with patch.object(registry, "AVI_MIRROR_FILES", (checks[0], (".tbi", len(data[1]), "incorrect"))):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    self.install(alphagenome_avi_source="huggingface")
        target = Path(result["output"])
        scores = avi_source.lookup_avi_alleles(target, [("1", 10001, "T", "A"), ("1", 10001, "A", "C")])
        self.assertEqual({key: s.raw_score for key, s in scores.items()}, {("chr1", 10001, "T", "A"): -0.03868})

    def test_failed_refresh_preserves_old_scores_and_index(self):
        path, _ = indexed(self.root, TSV)
        dest = Path(self.install(alphagenome_avi=path)["output"])
        with fake_remote(b"<html>Sign in</html>"), self.assertRaises(ValueError):
            self.install(alphagenome_avi_source="official")
        with fake_remote(TSV), patch("shutil.disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(ValueError, "Insufficient space"):
                self.install(alphagenome_avi_url="https://example.org/avi")
        self.assertEqual(dest.read_bytes(), path.read_bytes())
        self.assertTrue(avi_source.has_tabix_index(dest))
        self.assertTrue(manager.status(registry.AVI_ID, root=self.root)["installed"])

    def test_replacing_indexed_install_with_plain_tsv(self):
        path, _ = indexed(self.root, TSV)
        self.install(alphagenome_avi=path)
        with fake_remote(TSV):
            result = self.install(alphagenome_avi_url="https://example.org/avi?signature=private")
        self.assertFalse(result["tabix_indexed"])
        self.assertEqual(Path(result["output"]).read_bytes(), TSV)
        self.assertEqual(result["distribution"], "custom_url")

    def test_cli_selects_only_avi(self):
        args = build_parser().parse_args(["install", "--alphagenome-avi-source", "official"])
        with patch("genomi.interfaces.cli.call_operation") as call:
            args.func(args)
        call.assert_called_once_with(
            "genomi.install",
            {
                "libraries": registry.AVI_ID,
                "force": False,
                "alphagenome_avi_source": "official",
            },
        )


def _memory_file(data):
    stream = io.BytesIO(data)
    stream.size = len(data)
    return stream


class PublicAviSources(GenomiRuntimeTestCase):
    def test_local_lookup_needs_no_ensembl_or_atlas(self):
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError),
            patch.object(atlas_api, "fetch", side_effect=AssertionError),
        ):
            params = {"source": "local_avi", "variants": [TARGET]}
            self.assertEqual(call_operation(FETCH, params)["status"], "requires_library_install")
            path = self.genomi_home / "scores.vcf"
            path.write_bytes(VCF)
            manager.refresh(registry.AVI_ID, alphagenome_avi=path)
            result = call_operation(FETCH, params)
            score = result["variant_predictions"][0]["predictions"]["alphagenome_avi"]
            self.assertEqual((score["raw_score"], score["phred"]), (-0.03868, 1.06466))

    def test_api_explicit_public_batch_preserves_allele_identity(self):
        params = {"source": "public_atlas_api", "variants": [TARGET, {**TARGET, "alt": "G"}, {"rsid": "rs1"}]}
        variants = [
            SimpleNamespace(chromosome="chr1", position=10001, reference_bases="T", alternate_bases=alt)
            for alt in ("G", "A")
        ]
        response = SimpleNamespace(
            obs={"variant": variants}, X=np.array([[1.2], [-0.3]]), layers={"quantiles": np.array([[0.999], [0.99]])}
        )
        with (
            patch.dict(os.environ, ALPHAGENOME_API_KEY="fake"),
            patch.object(atlas_api, "_request", return_value=response) as request,
        ):
            result = call_operation(FETCH, params)
        self.assertEqual(request.call_args.args[0], [("chr1", 10001, "T", alt) for alt in ("A", "G")])
        a, g, unsupported = result["variant_predictions"]
        self.assertAlmostEqual(a["predictions"]["alphagenome_avi"]["phred"], 20)
        self.assertEqual(g["predictions"]["alphagenome_avi"]["raw_score"], 1.2)
        self.assertEqual(unsupported["coverage_state"], "out_of_scope_for_input")
        self.assertEqual(result["models"][0]["source"], registry.ATLAS_API_ID)

    def test_out_of_scope_and_unavailable_are_distinct(self):
        params = {"source": "public_atlas_api", "variants": [TARGET]}
        with patch.dict(os.environ, ALPHAGENOME_API_KEY=""):
            unavailable = call_operation(FETCH, params)
            self.assertEqual(unavailable["status"], "source_unavailable")
            self.assertEqual(unavailable["reason"], "alphagenome_api_key_missing")
            unsupported = call_operation(FETCH, {**params, "genome_build": "GRCh37"})
            self.assertEqual(unsupported["coverage_state"], "out_of_scope_for_input")

    def test_mcp_install_selects_avi_only_when_source_given(self):
        result = call_operation("genomi.install", {"alphagenome_avi_source": "official"})
        self.assertEqual(result["libraries_requested"], registry.AVI_ID)

    def test_signed_url_is_in_worker_environment_only(self):
        from genomi.runtime import background_jobs

        url = "https://example.org/v?sig=temporary"
        with patch("subprocess.Popen") as proc, patch.object(background_jobs, "_reap_detached_process"):
            proc.return_value.pid = os.getpid()
            job = background_jobs.start_operation_job("genomi.install", {"alphagenome_avi_url": url})
        self.assertEqual(job["params"], {"libraries": registry.AVI_ID})
        self.assertEqual(proc.call_args.kwargs["env"]["GENOMI_ALPHAGENOME_AVI_URL"], url)

    def test_background_install_can_be_polled_and_reused_without_storing_the_source_url(self):
        from genomi.runtime import background_jobs

        params = {"alphagenome_avi_url": "https://example.org/v?sig=first"}
        with patch("subprocess.Popen") as proc, patch.object(background_jobs, "_reap_detached_process"):
            proc.return_value.pid = os.getpid()
            job = background_jobs.start_operation_job("genomi.install", params)
            polled = background_jobs.wait_for_job(job["job_id"], timeout_seconds=0)
            retry = background_jobs.start_operation_job("genomi.install", params)
            other = background_jobs.start_operation_job(
                "genomi.install", {"alphagenome_avi_url": "https://example.org/v?sig=other"}
            )

        self.assertEqual(polled["status"], "running")
        self.assertEqual(polled["params"], {"libraries": registry.AVI_ID})
        self.assertTrue(retry["reused_existing"])
        self.assertEqual(job["job_id"], retry["job_id"])
        self.assertNotEqual(job["job_id"], other["job_id"])
        self.assertEqual(proc.call_count, 2)
        self.assertNotIn(params["alphagenome_avi_url"], Path(job["job_path"]).read_text())
        self.assertEqual(job["params_digest"], background_jobs.operation_params_digest("genomi.install", params))

    def prepare_personal_vcf(self):
        from tests.test_personal_effect_predictions import _SAMPLE_VCF

        sample = Path(self._home_tmp.name) / "sample.vcf"
        sample.write_text(_SAMPLE_VCF)
        call_operation("genomi.parse_source", {"source": str(sample)})
        vcf = VCF[: VCF.index(b"1\t10001")] + b"1\t1500\t.\tC\tT,A,G\t.\t.\traw=4,-0.1,0;phred=40,22,0\n"
        return indexed(self.genomi_home, vcf, vcf=True)

    def install_personal_mirror(self):
        data = [file.read_bytes() for file in self.prepare_personal_vcf()]
        checks = tuple((suffix, len(b), hashlib.sha256(b).hexdigest()) for suffix, b in zip(("", ".tbi"), data))
        with (
            patch.object(registry, "AVI_MIRROR_FILES", checks),
            patch.object(avi_transfer, "RemoteFile", side_effect=lambda url: _memory_file(data[int(url.endswith(".tbi"))])),
        ):
            install = manager.refresh(registry.AVI_ID, alphagenome_avi_source="huggingface")
        return Path(install["output"])

    def test_release_immediately_after_first_match(self):
        from tests.test_personal_effect_predictions import MATCH_OP, QUERY_OP

        self.install_personal_mirror()
        result = call_operation(MATCH_OP, {"remove_shared_download": True})
        self.assertEqual(result["materialization_state"], "completed")
        self.assertEqual(result["shared_download"]["status"], "removed")
        self.assertFalse(manager.status(registry.AVI_ID)["installed"])
        self.assertEqual(call_operation(QUERY_OP, {"include_local_context": False})["total_matching_variants"], 1)

    def test_shared_download_is_released_only_after_verified_whole_genome_match(self):
        from tests.test_personal_effect_predictions import MATCH_OP, QUERY_OP

        output = self.install_personal_mirror()
        sibling = output.parent / "my-original.zip"
        sibling.write_bytes(b"original")
        size = sum(p.stat().st_size for p in output.parent.glob(output.name + "*"))
        remove = {"remove_shared_download": True}
        with self.assertRaises(OperationError):
            call_operation(MATCH_OP, {**remove, "chromosomes": ["1"]})
        self.assertTrue(manager.status(registry.AVI_ID)["installed"])
        match = call_operation(MATCH_OP, {})
        self.assertEqual(match["shared_download"], {"status": "retained", "bytes": size})
        self.assertIn({"parameter": "remove_shared_download", "value": False}, match["defaults_applied"])
        with patch("genomi.capabilities.variant.effect_prediction.personal_store.compute_score_summary", return_value={}):
            guarded = call_operation(MATCH_OP, remove)
            self.assertEqual(guarded["shared_download"]["status"], "retained")
        self.assertTrue(manager.status(registry.AVI_ID)["installed"])
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            released = call_operation(MATCH_OP, remove)
            self.assertEqual(released["shared_download"], {"status": "removed", "bytes": size})
            self.assertEqual(set(output.parent.iterdir()), {sibling, output.parent / ".avi.lock"})
            self.assertEqual(sibling.read_bytes(), b"original")
            self.assertFalse(manager.status(registry.AVI_ID)["installed"])
            self.assertEqual(call_operation(MATCH_OP, {})["materialization_state"], "reused_personal_store")
            queried = call_operation(QUERY_OP, {"include_local_context": False})
            self.assertEqual(queried["total_matching_variants"], 1)

    def test_personal_mirror_match_uses_only_carried_alt(self):
        from tests.test_personal_effect_predictions import MATCH_OP, QUERY_OP

        path, _ = self.prepare_personal_vcf()
        manager.refresh(registry.AVI_ID, alphagenome_avi=path)
        with patch.object(atlas_api, "fetch", side_effect=AssertionError):
            match = call_operation(MATCH_OP, {"remove_shared_download": True})
            self.assertEqual(match["shared_download"]["status"], "unmanaged")
            self.assertTrue(path.is_file())
            self.assertTrue(manager.status(registry.AVI_ID)["installed"])
            self.assertEqual(match["coverage_audit"]["matched_snv_alleles"], 1)
            result = call_operation(QUERY_OP, {"include_local_context": False})
        self.assertEqual([(v["alt"], v["prediction"]["phred"]) for v in result["variants"]], [("A", 22.0)])
