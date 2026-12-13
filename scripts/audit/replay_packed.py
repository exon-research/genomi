"""Compare complete reader payloads and measured costs on two public callsets."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import tempfile
import time

from scripts.audit.genome import measure, verify_public_input


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def compare(agi, pin):
    """Alternate two hot readers. Include authorization in each batch on both."""
    from genomi.active_genome_index.read_scope import single_snapshot_batch
    from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
    from genomi.operations.registry.agi_access import open_agi

    with agi.connect() as db:
        stride = pin.rows // 256
        targets = [tuple(db.execute("select chrom, pos from records where rowid=?",
                                    (1 + i * stride,)).fetchone()) for i in range(256)]
    windows = [(c, p, p + 100) for c, p in targets[::16]]
    anchors = agi.query_anchors(targets)
    names = [r["id"].split(";")[0] for group in anchors for r in group if r["id"]][:256]
    panel = []
    for (chrom, pos), group in zip(targets, anchors, strict=True):
        if len(group) != 1:
            continue
        ref, alt = group[0]["ref"], group[0]["alt"]
        if ref and alt and len(ref) == len(alt) == 1 and alt.isalpha():
            panel.append(dict(chrom=chrom, pos=pos, variant_index=len(panel), reference_allele=ref,
                              other_allele=ref, effect_allele=alt, effect_weight=(-1)**len(panel)*0.125))

    def open_current():
        return open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="public storage audit")

    def verify():
        with pin.open():
            pass

    measure("agi_authorize_verify", open_current, 4)
    measure("compact_authorize_verify", verify, 4)
    with single_snapshot_batch(), pin.open() as compact:
        open_current()

        def paired(label, fn):
            times = {"agi": [], "compact_fresh": [], "compact_reuse": []}
            expected = None
            for i in range(8):
                compact.clear()
                order = ["compact_fresh", "compact_reuse"]
                order.insert(0 if i % 2 == 0 else 2, "agi")
                for name in order:
                    start = time.perf_counter_ns()
                    result = fn(open_current() if name == "agi" else compact)
                    times[name].append((time.perf_counter_ns() - start) / 1e6)
                    if expected is None:
                        expected = result
                    if result != expected:
                        raise AssertionError(f"Mismatch in {label} for {name}")
            print(json.dumps(dict(
                stage=label, count=len(expected), sha256=_digest(expected),
                **{k + "_ms": round(statistics.median(v[1:]), 3) for k, v in times.items()}
            )), flush=True)

        paired("one", lambda r: r.query_anchors(targets[:1]))
        paired("anchors", lambda r: r.query_anchors(targets))
        paired("windows", lambda r: r.query_regions(windows))
        paired("sites", lambda r: r.classify_site_calls(targets))
        paired("dosage", lambda r: r.dosage_for_variants(panel))
        if names:
            paired("identifiers", lambda r: r.query_anchors(names, limit=2, pass_only=True))
        paired("nearby", lambda r: r.query_regions([(c, p, p + 50_000) for c, p in targets[:4]], limit=100))
        paired("gaps", lambda r: r.classify_site_calls([(c, p + 17) for c, p in targets]))
        # One panel, three distinct questions. Keep the full first-gather cost.
        def workflow(r):
            return [r.query_anchors(targets, pass_only=True),
                    r.classify_site_calls(targets, min_depth=20), r.dosage_for_variants(panel)]
        paired("workflow", workflow)


def run(source, build, root, *, eager):
    verify_public_input(source, build)
    from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
    from genomi.operations import call_operation
    from genomi.operations.registry.agi_access import open_agi
    from scripts.audit.packed_vcf import Pin

    measure("register", lambda: call_operation(
        "genomi.parse_source", {"source": str(source), "genome_build": build}), 1)
    agi = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="public storage audit")
    pin = measure("copy_index_validate_pin", lambda: Pin.create(source, root / "compact"), 1)
    sizes = {path.name: path.stat().st_size for path in pin.files}
    print(json.dumps(dict(rows=pin.rows, agi_bytes=agi.agi_path.stat().st_size, sizes=sizes,
                          compact_bytes=sum(sizes.values()), directory_sha256=pin.hashes[1])), flush=True)
    projected = measure("registered_copy_index_validate_pin",
                        lambda: Pin.create(source, root / "projected", layout="registered"), 1)
    if projected.hashes != pin.hashes:
        raise AssertionError("Source scan differs from registered projection")
    if eager:
        alternative = measure("eager_copy_index_validate_pin",
                              lambda: Pin.create(source, root / "eager", layout="eager"), 1)
        if pin.hashes != alternative.hashes:
            raise AssertionError("Lazy scan differs from fully decoded scan")
    compare(agi, pin)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("build", choices=("GRCh37", "GRCh38"))
    parser.add_argument("--eager", action="store_true", help="Also decode every source line at build time")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(GENOMI_HOME=str(Path(temp) / "registry"), GENOMI_CONTEXT="",
                          GENOMI_SESSION_ID="public-packed", GENOMI_MCP_BACKGROUND="0")
        run(args.path.resolve(), args.build, Path(temp), eager=args.eager)
