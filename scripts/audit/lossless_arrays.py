"""Compare registered synthetic chip calls with the same intake and INFO packing disabled.

Run from the repository root with python -m scripts.audit.lossless_arrays.
This checks logical observations after provider normalization, not source formatting.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from genomi.active_genome_index import _agi_schema
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.active_genome_index.source_intake import SUPPORTED_CONSUMER_ARRAY_FORMATS
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin, LOCUS_MODEL


_REVISION_FIELDS = {
    "agi_snapshot_id", "agi_build_revision", "agi_snapshot_created_at",
    "active_genome_index_started_at", "active_genome_index_completed_at",
}


def unusual_calls(provider):
    """Preserve an assayed locus even if its genotype cannot justify a call."""
    if provider == "ancestrydna":
        return [("blank", "\t", "--"), ("missing_first", "\tG", "-G"),
                ("missing_second", "G\t", "G-"), ("overlong", "A\tAG", "AAG")]
    return [("blank", "", ""), ("overlong", "AAG", "AAG")]


def append_unusual(path, provider):
    rows = []
    with path.open("a", encoding="utf-8", newline="") as out:
        for pos, (label, raw, expected) in enumerate(unusual_calls(provider), 90000):
            if provider in {"myheritage", "ftdna"}:
                out.write(f'"{label}","1","{pos}","{raw}"\r\n')
            else:
                out.write(f"{label}\t1\t{pos}\t{raw}\r\n")
            rows.append((label, "1", pos, expected, False))
    return rows


def probe_gaps(source, provider):
    """Report pre/post intake behavior even when a provider discarded a locus."""
    truth = append_unusual(source, provider)
    sites = [(chrom, pos) for _, chrom, pos, _, _ in truth]
    variants = [dict(chrom=c, pos=p, variant_index=i, effect_allele="A", effect_weight=1.0)
                for i, (c, p) in enumerate(sites)]
    outputs = []
    for control in (True, False):
        reader, _ = build(source, provider, control)
        states = reader.classify_site_calls(sites)
        calls = reader.dosage_for_variants(variants)
        hits = reader.query_anchors(sites)
        outputs.append([
            dict(probe=spec[0], genotype=group[0]["genotype"] if group else None, state=state["state"],
                 dosage=call.get("effect_allele_dosage"), ploidy=call.get("ploidy"), reason=call.get("reason"))
            for spec, state, call, group in zip(truth, states, calls, hits, strict=True)
        ])
    assert outputs[0] == outputs[1]
    print(json.dumps(dict(provider=provider, matches_unpacked_control=True, results=outputs[1])), flush=True)


def challenge(path, provider):
    """Append known calls to the fixture header. One input crosses the writer's batch boundary."""
    genotypes = ["AG", "GA", "ag", "TT", "CC", "ID", "DI", "II", "DD", "--", "00", "NN", "A0", "-G"]
    if provider != "ancestrydna":
        genotypes += ["A", "G", "."]
    lines = path.read_text().splitlines()
    rows = []
    for i in range(50_017 if provider == "23andme" else 41):
        raw = genotypes[i % len(genotypes)]
        label = "probe_α" if i == 0 else f"rs{910000000 + i}"
        chrom = ("chr1", "2", "chrX", "Y", "MT")[i % 5]
        pos = 10_000 + i
        if provider == "ancestrydna":
            lines.append(f"{label}\t{chrom}\t{pos}\t{raw[0]}\t{raw[1]}")
        elif provider in {"myheritage", "ftdna"}:
            lines.append(f'"{label}","{chrom}","{pos}","{raw}"')
        else:
            lines.append(f"{label}\t{chrom}\t{pos}\t{raw}")
        rows.append((label, chrom.removeprefix("chr"), pos, raw.upper(), raw not in {"--", "00", "NN", "A0", "-G", "."}))
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode())
    return rows + append_unusual(path, provider)


def build(source, provider, control):
    seen = []
    original = _agi_schema.pack_info

    def measure(db, fields):
        seen.append(len(fields))
        return list(fields) if control else original(db, fields)

    with patch.object(_agi_schema, "pack_info", measure):
        result = call_operation("genomi.parse_source", dict(source=str(source), force=True, genome_build="GRCh37"))
    assert result["source_format"] == provider and result["status"] == "completed"
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="checking synthetic chip observations")
    assert reader.complete and reader.callset_scope() == "array_positions"
    return reader, seen


def compare(case, path, provider, truth):
    control, baseline = build(path, provider, True)
    current, batches = build(path, provider, False)
    assert current.verified_snapshot_id != control.verified_snapshot_id
    assert baseline == batches and sum(batches) == len(truth)
    digest = sha256(path.read_bytes()).hexdigest()
    path.unlink()  # Both snapshots must remain readable independently of the intake.
    with control.connect() as old, current.connect() as new:
        for table in ("stats", "source_header_lines"):
            sql = f"select * from {table} order by 1"
            assert list(old.execute(sql)) == list(new.execute(sql)), (case, table)
        metadata = []
        for db in (old, new):
            meta = {k: json.loads(v) for k, v in db.execute("select * from metadata")}
            assert meta["source_content_sha256"] == digest and meta["genome_build"] == "GRCh37"
            metadata.append({k: v for k, v in meta.items() if k not in _REVISION_FIELDS})
            blocks = db.execute("select count(*) from info_blocks").fetchone()[0]
            packed = db.execute("select count(*) from records where typeof(info)='integer'").fetchone()[0]
            assert blocks == packed == 0
        assert metadata[0] == metadata[1], case
        sql = "select * from records order by rowid"
        for n, (a, b, spec) in enumerate(zip(old.execute(sql), new.execute(sql), truth, strict=True), 1):
            assert a == b, (case, n)
            label, chrom, pos, gt, called = spec
            expected = dict(
                chrom=chrom, chrom_sort=int({"X": 23, "Y": 24, "MT": 25}.get(chrom, chrom)),
                pos=pos, end=pos, rsid=label, sample_index=0, sample_name=provider, info_genes="[]",
                info=".", ref=".", alt=".", qual=None, filter="PASS" if called else "NO_CALL",
                is_variant=0, format="GT_ARRAY", sample=gt, genotype=gt, depth=None, genotype_quality=None,
                offset=n, line_length=0, record_kind="array_call" if called else "array_no_call",
                observed_alleles=json.dumps(list(gt)) if called else None,
            )
            assert dict(b) == expected, (case, n, dict(b), expected)
    check_panel(case, current, truth)
    return Counter(rows=len(truth), no_calls=sum(not row[-1] for row in truth), pack_info_calls=len(batches),
                   files=1, packed_fields=packed, info_blocks=blocks)


def check_panel(case, reader, truth):
    for start in range(0, len(truth), 512):
        group = truth[start:start + 512]
        sites = [(chrom, pos) for _, chrom, pos, _, _ in group]
        variants = [
            dict(chrom=chrom, pos=pos, variant_index=i, effect_weight=1.0,
                 effect_allele="I" if "I" in gt or "D" in gt else "G")
            for i, (_, chrom, pos, gt, _) in enumerate(group)
        ]
        states = reader.classify_site_calls(sites)
        dosage = reader.dosage_for_variants(variants)
        anchors = reader.query_anchors([r[0] for r in group], pass_only=True)
        for spec, state, result, variant, hits in zip(group, states, dosage, variants, anchors, strict=True):
            label, _, _, gt, called = spec
            assert state["state"] == ("called" if called else "no_call"), (case, label, state)
            if called:
                assert len(hits) == 1 and hits[0]["observed_alleles"] == list(gt), (case, label)
                assert result["status"] == "matched" and result["ploidy"] == len(gt), (case, label, result)
                assert result["effect_allele_dosage"] == gt.count(variant["effect_allele"]), (case, label)
            else:
                assert not hits and result["status"] == "missing" and result["reason"] == "no_call", (case, label)


def run(probe=False):
    total = Counter()
    formats = Counter()
    original = [(v["rsid"], v["chrom"], v["pos"], v["bases"], True) for v in LOCUS_MODEL]
    for case, provider, write in ActiveGenomeIndexContractFixtureMixin()._source_cases():
        if provider not in SUPPORTED_CONSUMER_ARRAY_FORMATS:
            continue
        formats[provider] += 1
        for extend in ([False, True] if case.endswith(("_txt", "_csv")) else [False]):
            if probe and not extend:
                continue
            name = case + ("_challenge" if extend else "")
            with TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GENOMI_HOME": str(Path(tmp) / "db"), "GENOMI_SESSION_ID": "synthetic-array-audit",
                "GENOMI_CONTEXT": "", "GENOMI_MCP_BACKGROUND": "0",
            }):
                source = write(Path(tmp) / "array")
                if probe:
                    probe_gaps(source, provider)
                    continue
                truth = original + (challenge(source, provider) if extend else [])
                counts = compare(name, source, provider, truth)
                print(json.dumps(dict(case=name, **counts)), flush=True)
                total.update(counts)
    assert set(formats) == SUPPORTED_CONSUMER_ARRAY_FORMATS and set(formats.values()) == {6}
    if not probe:
        print(json.dumps(dict(wrappers=formats, **total)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="Only report blank and malformed genotype handling")
    if not __debug__:
        raise RuntimeError("Assertions are required for this audit")
    run(parser.parse_args().probe)
