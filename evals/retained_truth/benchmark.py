"""Small, SHA-pinned public Illumina alignment tests for retained observations."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import tempfile

import numpy as np
import pysam

from genomi.active_genome_index import genome_tracks, read_capture, read_review, repeat_review, repeat_windows
from genomi.active_genome_index.retained_assessment import assess_observations
from genomi.active_genome_index.source_intake.projection import engine
from genomi.active_genome_index.retained_indels import review_spanning
from genomi.active_genome_index.retained_windows import ProjectedWindow
from genomi.runtime.parameters.observations import READ_DEPTH
from genomi.runtime.parameters.sensitivity import READ_PROFILES, use_thresholds
from genomi.runtime.research_parameters import parameter_groups, research_parameters

HERE = Path(__file__).parent
# Truth contig, first 0-based benchmark base, BAM, reference slice, BAM virtual block offset.
CASES = [
    ("20", 10_000_000, "NA12878_S1.chr20.10_10p1mb.bam", "hs37d5.fa.slice", None),
    (
        "chr20",
        10_000_000,
        "HG002.chr20.10_10p1mb.bam",
        "GCA_000001405.15_GRCh38_no_alt_analysis_set.fa.slice",
        None,
    ),
    (
        "chr20",
        10_000_000,
        "HG003.chr20.10_10p1mb.bam",
        "GCA_000001405.15_GRCh38_no_alt_analysis_set.fa.slice",
        None,
    ),
    ("chr7", 117_500_000, "7.bam.range", "7.ref.range", 44848),
    ("chrX", 101_350_000, "X.bam.range", "X.ref.range", 62550),
]


def verify(root, fetch):
    root.mkdir(parents=True, exist_ok=True)
    for name, row in json.loads((HERE / "inputs.json").read_text()).items():
        path = root / name
        if not path.exists() and fetch:
            args = ["--range", row["range"]] if "range" in row else []
            subprocess.run(
                [
                    "curl",
                    "-fsSL",
                    "--retry",
                    "3",
                    "--max-filesize",
                    str(row["size"]),
                    *args,
                    "-o",
                    str(path),
                    row["url"],
                ],
                check=True,
            )
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != row["sha256"]:
                raise ValueError(name)


def targets(root, chrom, start, seq, key):
    bed = ("benchmark." if key == "20250117" else "") + key + ".bed"
    confident = set()
    with (root / bed).open() as stream:
        for line in stream:
            c, left, right, *_ = line.split()
            if c == chrom:
                confident.update(range(max(start, int(left)), min(start + 100000, int(right))))
    positives, occupied = [], set()
    vcf = root / (key + ".vcf.gz")
    with pysam.TabixFile(str(vcf)) as source:
        for line in source.fetch(chrom, start - 100, start + 100100):
            _, p, _, ref, alts, _, filt, _, fmt, sample = line.split("\t")
            i = int(p) - 1
            occupied.update(range(i - 50, i + len(ref) + 50))
            if filt not in (".", "PASS") or not all(j in confident for j in range(i - 21, i + len(ref) + 21)):
                continue
            gt = sample.split(":")[fmt.split(":").index("GT")]
            for allele in sorted(set(gt.replace("|", "/").split("/")) - {"0", "."}):
                alt = alts.split(",")[int(allele) - 1]
                if max(len(ref), len(alt)) <= 30 and set(ref + alt) <= set("ACGT"):
                    positives.append((chrom, i + 1, ref, alt))
    negatives = []
    for i in range(start + 50, start + 99950, 251):
        if i in occupied or not all(k in confident for k in range(i - 21, i + 23)):
            continue
        bases = seq[i - start + 2000 : i - start + 2002]
        negatives.extend(
            [(chrom, i + 1, bases[0], "A" if bases[0] != "A" else "T"), (chrom, i + 1, bases, bases[0])]
        )
    if not positives or not negatives:
        raise ValueError("empty_truth_group")
    return positives, negatives


def alignments(root, tmp, file, offset, start, *, header_file="hg2.header", width=100000):
    path = root / file
    if offset is not None:
        # Header occupies the first BGZF block. BAI linear chunks give the inner offsets.
        header = (root / header_file).read_bytes()
        end = struct.unpack_from("<H", header, 16)[0] + 1
        body = path.read_bytes()
        path = tmp / "slice.bam"
        path.write_bytes(
            header[:end] + body + bytes.fromhex("1f8b08040000000000ff0600424302001b0003000000000000000000")
        )
    with pysam.AlignmentFile(path) as bam:
        if offset is not None:
            bam.seek((end << 16) + offset)
        for read in bam:
            if read.reference_start >= start + width + 1000:
                return
            if start - 1000 <= read.reference_start and not read.flag & 0xF04:
                yield read
        if offset is not None:
            raise ValueError("short_bam_range")


def evidence(root, tmp, case, seq, alleles, *, replay=False):
    chrom, start, bam, _, offset = case
    shift = start - 2000
    fasta = tmp / "slice.fa"
    fasta.write_text(f">{chrom}\n{seq}\n")
    pysam.faidx(str(fasta))
    projected, fragments = bytearray(), defaultdict(dict)
    for r in alignments(root, tmp, bam, offset, start):
        if r.reference_name.removeprefix("chr") != chrom.removeprefix("chr"):
            raise ValueError("alignment_build")
        fields = r.to_string().split("\t")[:11]
        fields[2], fields[3] = chrom, str(r.reference_start - shift + 1)
        projected.extend(("\t".join(fields) + "\n").encode())
        fragments[r.query_name][r.is_read2] = (
            r.get_forward_sequence().encode(),
            (r.qual[::-1] if r.is_reverse else r.qual).encode(),
        )
    matrix = np.zeros((16, len(seq)), np.uint8)
    bins, _, _ = engine.pack(bytes(projected), {chrom: len(seq)}, bytearray(655360))
    for name, tile, runs in bins:
        assert tile == 0 and name == chrom
        engine.accumulate(runs, seq.encode(), matrix)
    local = [(chrom, pos - shift, ref, alt) for _, pos, ref, alt in alleles]
    with pysam.FastaFile(str(fasta)) as fa:
        panel, rejected = read_review._panel(fa, local, {})
    assert "reference_mismatch" not in rejected.values()
    paths = (tmp / "one.fq", tmp / "two.fq")
    with paths[0].open("wb") as a, paths[1].open("wb") as b:
        for i, pair in enumerate(fragments.values()):
            if len(pair) == 2:
                for reverse, out in [(False, a), (True, b)]:
                    bases, quals = pair[reverse]
                    out.write(f"@{i}\n".encode() + bases + b"\n+\n" + quals + b"\n")
    if replay:
        with closing(sqlite3.connect(":memory:")) as db:
            capture = read_capture.Capture(db, 1)
            counts, ambiguous, _ = read_review._tally(paths, panel, capture)
            assert not capture.dropped
            genome_tracks.initialize(db)
            for i in range(0, len(seq), genome_tracks.BLOCK):
                end = i + genome_tracks.BLOCK
                db.execute("insert into agi_genome_blocks values(?,?,?,?,?)",
                           genome_tracks.encode(1, chrom, i+1, seq[i:end].encode(), matrix[:, i:end]))
            window = ProjectedWindow(db, 1)
            spans = {t: window.spanning(1, *t) for t in local if max(map(len, t[2:])) > 1}
    else:
        counts, ambiguous, _ = read_review._tally(paths, panel)
    for allele, target in zip(alleles, local, strict=True):
        _, pos, ref, alt = target
        tally = counts[target]
        row = dict(
            state=rejected.get(target, "observed" if tally else "no_informative_pair"),
            reference_pairs=tally[ref],
            alternate_pairs=tally[alt],
            ambiguous_pairs=ambiguous[target],
            other_pairs=sum(tally.values()) - tally[ref] - tally[alt],
        )
        points = [
            genome_tracks._point(j + 1 + shift, seq[j], matrix[:, j].tolist())
            for j in range(pos - 1, pos - 1 + len(ref))
        ]
        yield (allele, row, points, spans.get(target)) if replay else (allele, row, points)
    if chrom == "chr7":
        yield repeat_check(seq, shift, fragments)


def repeat_check(seq, shift, fragments):
    i = 117548607 - 1 - shift
    ref = seq[i - 28 : i + 29 + 21].encode()
    assert ref[28:-21] == b"TG" * 11 + b"T" * 7
    with closing(sqlite3.connect(":memory:")) as db:
        target = repeat_windows.Repeat(
            "CFTR", "7", 29, ref[28:-21], left=ref[:28], right=ref[-21:], state="ready"
        )
        capture = read_capture.Capture(db, 1)
        for reads in fragments.values():
            if len(reads) == 2:
                pair = (*reads[False], *reads[True])
                if target.observe(pair, 30):
                    capture.retain({("7", 29)}, pair)
        genome_tracks.initialize(db)
        db.execute("insert into agi_genome_tracks values(?,?)", (1, json.dumps({"state": "observed"})))
        db.execute(
            "insert into agi_genome_blocks values(?,?,?,?,?)",
            genome_tracks.encode(1, "7", 1, ref, np.zeros((16, len(ref)), np.uint8)),
        )
        return repeat_review.review(
            db, {"member": 1, "repeat": target.result(), "min_allele_and_boundary_phred": 30}
        )


def repeat_controls(root):
    """Two additional HG002 libraries, using sequence-identical reference windows."""
    seq = "".join((root / "7.ref.range").read_text().split()).upper()
    shift = 117498000
    center = 117548607 - 1 - shift
    ref37 = "".join((root / "nist.ref").read_text().split()).upper()
    assert seq[center - 28 : center + 50] == ref37[971:1049]
    observations = {}
    for label, name, offset, start in [
        ("HG002_AVITI_GRCh38", "aviti", 3436, 117548607),
        ("HG002_Illumina50x_GRCh37", "nist", 4444, 117188661),
    ]:
        fragments = defaultdict(dict)
        with tempfile.TemporaryDirectory() as tmp:
            for r in alignments(
                root,
                Path(tmp),
                name + ".range",
                offset,
                start - 1000,
                header_file=name + ".header",
                width=2000,
            ):
                assert r.reference_name.removeprefix("chr") == "7"
                fragments[r.query_name][r.is_read2] = (
                    r.get_forward_sequence().encode(),
                    (r.qual[::-1] if r.is_reverse else r.qual).encode(),
                )
        obs = repeat_check(seq, shift, fragments)
        pair = {(x["tg"], x["poly_t"]) for x in obs.get("candidate_pair", [])}
        if name == "aviti":
            assert obs["state"] == "candidate_pair" and pair == {(10, 7), (12, 7)}
        else:
            assert obs["state"] == "unresolved"
        observations[label] = obs
    return observations


def assess_probe(a, panel, points, ploidy, spans):
    review = assess_observations(a, panel, points, ploidy=ploidy)
    return review_spanning(a, review, spans, panel["reference_pairs"])


def evaluate(root, case, examples):
    chrom, start, _, ref, _ = case
    seq = "".join((root / ref).read_text().split()).upper()
    assert len(seq) == 104000
    key = "HG001" if chrom == "20" else case[2][:5] if chrom == "chr20" else "20250117"
    positives, negatives = targets(root, chrom, start, seq, key)
    labels = set(positives)
    # Add one insertion probe at each reference site used for deletion testing.
    negatives.extend([(c, p, r[0], r[0] + "A") for c, p, r, _ in negatives if len(r) == 2])
    properties = parameter_groups()["retained_reads"]["properties"]
    counters = defaultdict(Counter)
    ploidy = 1 if chrom == "chrX" else 2
    with tempfile.TemporaryDirectory() as tmp:
        for obs in evidence(root, Path(tmp), case, seq, sorted(positives + negatives), replay=True):
            if isinstance(obs, dict):
                truth = {a[2:] for a in positives if a[1] == 117548606}
                assert truth == {("ATG", "A"), ("ATG", "ATGTG")}
                pair = {(x["tg"], x["poly_t"]) for x in obs.get("candidate_pair", [])}
                assert not pair or pair == {(10, 7), (12, 7)}
                counters["CFTR"] = obs
                continue
            a, panel, points, spans = obs
            state = assess_observations(a, panel, points, ploidy=ploidy)["state"]
            truth = "alternate" if a in labels else "reference"
            group = truth + ("_snv" if len(a[2]) == len(a[3]) == 1 else "_short")
            if group == "reference_short" and len(a[3]) > len(a[2]):
                group = "reference_insertion"
            counters[group][state] += 1
            if len(a[2]) != len(a[3]):
                probe = assess_probe(a, panel, points, ploidy, spans)
                kind = "insertion" if len(a[3]) > len(a[2]) else "deletion"
                counters["replay_" + truth + "_" + kind][probe["state"]] += 1
                if truth == "alternate" and probe["state"] == "indel_reference_supported":
                    raise ValueError(f"false indel reference {a}")
                if probe["state"] == "indel_reference_supported":
                    examples.setdefault((key, chrom, kind, "replay"),
                                        [key, a, panel, points, ploidy, truth, state, spans])
            for name, thresholds in READ_PROFILES.items():
                with use_thresholds(thresholds):
                    observed = assess_probe(a, panel, points, ploidy, spans)
                called = observed["state"] in {"reference_supported", "indel_reference_supported"}
                tally = counters[f"comparison_{name}"]
                tally[truth + "_probes"] += 1
                if truth == "alternate":
                    tally["false_reference"] += int(called)
                    if called:
                        raise ValueError(f"false reference {a} in {name}")
                elif called:
                    tally[observed["state"]] += 1
            for depth in (8, 9, 10):
                with research_parameters(properties, {READ_DEPTH.name: depth}):
                    review = assess_observations(a, panel, points, ploidy=ploidy)
                supported = review["state"] in ("reference_supported", "local_sequence_supported")
                tally = counters[f"min_read_depth_{depth}"]
                if truth == "alternate":
                    tally["alternate_probes"] += 1
                    tally["alternate_probes_depth_8_or_9"] += int(review.get("minimum_depth") in (8, 9))
                    tally["false_reference"] += int(supported)
                    if supported:
                        raise ValueError(f"false reference {a} at depth floor {depth}")
                elif group == "reference_snv":
                    tally["reference_snv_probes"] += 1
                    tally["reference_snv_supported"] += int(supported)
            if state in ("reference_supported", "local_sequence_supported") and truth == "alternate":
                raise ValueError(f"false reference {a}")
            if group != 'reference_insertion' and (a[1] == 117528429 or state in (
                "alternate_evidence",
                "reference_supported",
                "local_sequence_supported",
            )):
                examples.setdefault((key, chrom, group, state), [key, a, panel, points, ploidy, truth, state])
    return counters


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--examples", type=Path)
    args = parser.parse_args()
    verify(args.root, args.fetch)
    examples = {}
    labels = [
        "HG001_GRCh37_chr20",
        "HG002_GRCh38_chr20",
        "HG003_GRCh38_chr20",
        "HG002_GRCh38_chr7",
        "HG002_GRCh38_chrX",
    ]
    results = {label: evaluate(args.root, case, examples) for label, case in zip(labels, CASES, strict=True)}
    results["CFTR_additional_controls"] = repeat_controls(args.root)
    if args.examples:
        args.examples.write_text(
            "[\n" + ",\n".join(json.dumps(row) for row in examples.values() if len(row) == 7) + "\n]" + "\n"
        )
        replays = [row for row in examples.values() if len(row) == 8]
        args.examples.with_name("indels.json").write_text(
            "[\n" + ",\n".join(json.dumps(row) for row in replays) + "\n]\n"
        )
    print(json.dumps(results, indent=2, sort_keys=True))
