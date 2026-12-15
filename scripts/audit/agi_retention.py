"""Measure managed FASTQ storage in an isolated home. Only synthetic inputs are used.

Run with PYTHONPATH=src:. and native bwa-mem2, samtools and bcftools. Use
--archive to measure optional byte recovery after the compact import.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import tempfile
from unittest.mock import patch


def delivery(root, pairs):
    rng = random.Random(1729)
    span = 240_000
    sequence = "".join(rng.choices("ACGT", k=span))
    reference = root / "reference.fa"
    reference.write_text(f">1\n{sequence}\n")
    inputs = [root / f"synthetic.{i}.fq.gz" for i in (1, 2)]
    complement = str.maketrans("ACGT", "TGCA")
    with ExitStack() as stack:
        writers = [stack.enter_context(gzip.GzipFile(str(p), "wb", mtime=0)) for p in inputs]
        for i in range(pairs):
            start = rng.randrange(span - 400)
            fragment = list(sequence[start:start + 400])
            for pos in range((-start) % 1000, len(fragment), 1000):
                fragment[pos] = fragment[pos].translate(complement)
            mates = ("".join(fragment[:150]), "".join(fragment[-150:][::-1]).translate(complement))
            for j, read in enumerate(mates):
                quality = "".join(rng.choices("DEFGHI", k=len(read)))
                writers[j].write(f"@synthetic-{i}/{j + 1}\n{read}\n+\n{quality}\n".encode())
    return reference, inputs


def sizes(home):
    paths = [p for p in home.rglob("*") if p.is_file() and not p.is_symlink()]
    return {
        "home_bytes": sum(p.stat().st_size for p in paths),
        "temporary_alignment_bytes_remaining": sum(p.stat().st_size for p in paths if p.suffix in {".bam", ".bai"}),
        "derived_vcf_bytes_remaining": sum(p.stat().st_size for p in paths if p.suffix == ".vcf"),
        "snapshot_files": sum(p.name.endswith(".sqlite") and "work" in p.parts for p in paths),
    }


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(root, pairs, archive):
    from genomi.operations import call_operation
    from genomi.runtime import context

    reference, files = delivery(root, pairs)
    initial = {path.name: checksum(path) for path in files}
    parsed = call_operation("genomi.parse_source", {
        "source": str(files[0]), "genome_build": "GRCh38", "user_nickname": "synthetic",
        "reference_fasta": str(reference),
    })
    if parsed["status"] != "completed":
        raise RuntimeError(parsed["status"])
    current = context.active_accessible_agi_record()
    receipt = {
        "read_pairs": pairs,
        "fastq_bytes": sum(p.stat().st_size for p in files),
        "reference_bases": 240_000,
        "agi_snapshot_bytes": Path(current["agi_path"]).stat().st_size,
        "after_import": sizes(root / "home"),
    }
    assert initial == {path.name: checksum(path) for path in files}
    if archive:
        def operation(name, **params):
            return call_operation(f"active_genome_index.{name}", {
                "agi_snapshot_id": current["agi_snapshot_id"], **params,
            })

        operation("archive_originals", sources=[str(f) for f in files], confirmed_by_user=True)
        for path in files:
            path.rename(path.with_suffix(".offline"))
        checked = operation("verify_integrity")
        receipt.update(archive_bytes=checked["archive"]["stored_bytes"],
                       fragment_depth_runs=checked["alignment_depth_runs"],
                       call_records=checked["record_counts"], after_archive=sizes(root / "home"))
        operation("extract_originals", destination=str(root / "recovered"), confirmed_by_user=True)
        assert initial == {p.name: checksum(p) for p in (root / "recovered").iterdir()}
        receipt["recovered_bytes_verified"] = True
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--pairs", type=int, default=24_000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with patch.dict(os.environ, GENOMI_HOME=str(root / "home"), GENOMI_MCP_BACKGROUND="0",
                        GENOMI_SESSION_ID="synthetic", TMPDIR=folder):
            os.environ.pop("GENOMI_CONTEXT", None)
            os.environ.pop("GENOMI_SHARED_EVIDENCE_DB", None)
            os.chdir(folder)
            print(json.dumps(run(root, args.pairs, args.archive), indent=2))
