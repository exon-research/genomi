"""Replay the public HG002 SV truth calls through a disposable AGI. No read alignment."""

from collections import Counter
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.source_intake import parse_source

SHA256 = "1bc8e515189e32eb02a8a2050a4f70e88a80d9ad1d9fafe65ca1931d6f7b7f13"


def targets(path):
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != SHA256:
            raise ValueError("GIAB v0.6 digest mismatch")
    with gzip.open(path, "rt") as stream:
        for line in stream:
            if line.startswith("#"):
                continue
            chrom, pos, _, ref, alt, _, flag, _, fmt, sample = line.split()
            gt = dict(zip(fmt.split(":"), sample.split(":")))["GT"]
            if (flag == "PASS" and gt in {"0/1", "1/1"} and 50 < len(ref) <= 100_000
                    and len(alt) == 1 and ref.startswith(alt) and set(ref) <= set("ACGT")):
                yield (chrom, int(pos), ref, alt), gt


def run(root, truth, symbolic):
    path = root / ("events.vcf" if symbolic else "calls.vcf")
    with path.open("w") as out:
        out.write("##fileformat=VCFv4.2\n##reference=GRCh37\n")
        out.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tHG002\n")
        for (chrom, pos, ref, alt), gt in truth.items():
            info = "."
            if symbolic:
                info = f"END={pos + len(ref) - 1};SVTYPE=DEL"
                ref, alt = ref[0], "<DEL>"
            out.write(f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\t{info}\tGT\t{gt}\n")
    result = parse_source(str(path))
    reader = open_reader(result["outputs"]["agi_path"], need=ActiveGenomeIndexNeed.REFERENCE)
    calls = reader.long_deletion_assessments(list(truth))
    counts = Counter()
    for allele, gt in truth.items():
        row = calls[allele]
        expected = "loss" if gt == "0/1" else "zero_copy"
        state = row["long_deletion"]["state"]
        counts[state] += 1
        if not any(event["deletion_evidence"] == expected and event["pos"] == allele[1]
                   for event in row["structural_observations"]):
            raise ValueError((allele[:2], expected, state))
    return counts


if __name__ == "__main__":
    truth = dict(targets(Path(sys.argv[1])))
    if not truth:
        raise ValueError("empty truth set")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(GENOMI_HOME=tmp, GENOMI_MCP_BACKGROUND="0", GENOMI_SESSION_ID="public-sv")
        output = dict(genotypes=Counter(truth.values()))
        for symbolic, label in [(False, "sequence"), (True, "symbolic")]:
            output[label] = run(Path(tmp), truth, symbolic)
        print(json.dumps(output, sort_keys=True, indent=2))
