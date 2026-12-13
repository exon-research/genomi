"""Public-only storage alternative for raw VCF regions and identifiers.

This isolated experiment deliberately has no personal registry or routing.
It requires prepared, sorted, single-sample BGZF. Keep raw lines lossless.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing

import pysam

from scripts.audit.genome import measure, verify_public_input


def manifest(files):
    result = []
    for path in files:
        with path.open("rb") as handle:
            result.append(hashlib.file_digest(handle, "sha256").hexdigest())
    return result


def index_ids(db, source):
    db.execute(
        "create table ids(name text, voffset integer, primary key(name, voffset)) without rowid"
    )

    def entries():
        with pysam.BGZFile(str(source), "rb") as vcf:
            while True:
                offset = vcf.tell()
                line = vcf.readline()
                if not line:
                    break
                if line.startswith(b"#"):
                    continue
                names = line.split(b"\t", 3)[2]
                if names != b".":
                    for name in set(names.decode().split(";")):
                        yield name, offset

    with db:
        db.executemany("insert into ids values (?, ?)", entries())


def run(path, build, root):
    verify_public_input(path, build)
    copy = root / "calls.vcf.gz"
    tbi = root / "calls.vcf.gz.tbi"
    db_path = root / "ids.sqlite"
    files = (copy, tbi, db_path)

    def build_files():
        shutil.copyfile(path, copy)
        subprocess.run(["bcftools", "index", "-t", copy], check=True)
        with closing(sqlite3.connect(db_path)) as db:
            index_ids(db, copy)
        return manifest(files)

    pinned = measure("copy_index_pin", build_files, 1)
    assert measure("verify", lambda: manifest(files), 3) == pinned
    sizes = {p.name: p.stat().st_size for p in files}
    print(json.dumps(dict(bytes=sum(sizes.values()), files=sizes)), flush=True)
    total = int(subprocess.check_output(["bcftools", "index", "-n", copy]))
    stride = max(1, total // 256)
    targets = []
    with pysam.BGZFile(str(path), "rb") as vcf:
        for i, line in enumerate(line for line in vcf if not line.startswith(b"#")):
            if i % stride == 0 and len(targets) < 256:
                chrom, pos, names, _ = line.split(b"\t", 3)
                targets.append((chrom.decode(), int(pos), names.decode().split(";")[0], line))
    assert len(targets) == 256
    with pysam.TabixFile(str(copy)) as tabix, pysam.BGZFile(str(copy), "rb") as vcf, closing(
        sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    ) as db:

        def anchors():
            return [
                [line.encode() for line in tabix.fetch(c, p - 1, p) if int(line.split("\t", 2)[1]) == p]
                for c, p, _, _ in targets
            ]

        def windows():
            return [list(tabix.fetch(c, p - 1, p + 100)) for c, p, _, _ in targets[::16]]

        def identifiers():
            groups = []
            for _, _, name, _ in named:
                group = []
                for (offset,) in db.execute("select voffset from ids where name=? order by voffset", (name,)):
                    vcf.seek(offset)
                    group.append(vcf.readline())
                groups.append(group)
            return groups

        rows = measure("raw_anchors", anchors)
        assert all(t[3] in group for t, group in zip(targets, rows, strict=True))
        groups = measure("raw_windows_101", windows)
        with pysam.VariantFile(path) as original:
            for (c, p, _, _), group in zip(targets[::16], groups, strict=True):
                expected = [(r.pos, r.ref, r.alts) for r in original.fetch(c, p - 1, p + 100)]
                actual = [line.split("\t", 5) for line in group]
                assert expected == [(int(r[1]), r[3], tuple(r[4].split(","))) for r in actual]
        named = [target for target in targets if target[2] != "."]
        if named:
            matched = measure("identifier_groups", identifiers)
            assert all(t[3] in group for t, group in zip(named, matched, strict=True))
        print(json.dumps(dict(
            rows=total, anchors=len(rows), window_events=sum(map(len, groups)),
            identifier_entries=db.execute("select count(*) from ids").fetchone()[0],
            identifier_probes=len(named),
        )), flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(GENOMI_HOME=temp, GENOMI_CONTEXT="", GENOMI_SESSION_ID="public-bgzf")
        run(Path(sys.argv[1]).resolve(), sys.argv[2], Path(temp))
