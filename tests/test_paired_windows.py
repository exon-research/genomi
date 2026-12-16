"""A pair can support an exact allele window once. Coverage is never inferred."""
import gzip
import random

import pysam
import pytest

from genomi.active_genome_index import _portable_seeds, paired_windows as windows, read_review as review

ENGINES = list(dict.fromkeys([_portable_seeds, windows.engine]))


@pytest.fixture(params=ENGINES)
def engine(request, monkeypatch):
    monkeypatch.setattr(windows, "engine", request.param)


def pair(tmp_path, records, *, gz=True, eol=b"\n"):
    files = []
    for i in range(2):
        out = []
        for n, reads in enumerate(records):
            seq, quality = reads[i]
            head = f"@r{n}/{i+1} {i+1}:N:0:1".encode()
            out.extend((head, seq, b"+", quality))
        data = eol.join(out) + eol
        path = tmp_path / f"reads.{i+1}.fq"
        path.write_bytes(gzip.compress(data) if gz else data)
        files.append(path)
    return files


def read(seq):
    return seq, b"I"*len(seq)


def fasta(tmp_path, seq):
    path = tmp_path / "tiny.fa"
    path.write_bytes(b">chr1\n"+seq+b"\n")
    pysam.faidx(str(path))
    return pysam.FastaFile(str(path))


SEQ = bytes(random.Random(611).choices(b"ACGT", k=450))


@pytest.mark.parametrize("gz", [False, True])
def test_asymmetric_chunks_and_last_quality_without_newline(engine, tmp_path, monkeypatch, gz):
    monkeypatch.setattr(windows, "_CHUNK", 60)
    reads = [(read(SEQ[:65]), read(SEQ[145:310]))]*9
    paths = pair(tmp_path, reads, gz=gz, eol=b"\r\n")
    for p in paths:
        data = gzip.decompress(p.read_bytes()) if gz else p.read_bytes()
        data = data.rstrip(b"\r\n")
        p.write_bytes(gzip.compress(data) if gz else data)
    result = []
    assert windows.stream(paths, {SEQ[:21]}, result.append) == len(reads)
    assert result == [(*r1, *r2) for r1, r2 in reads]


@pytest.mark.parametrize("mutate", [
    lambda b: b.replace(b"@r1/", b"@r3/"),
    lambda b: b.replace(b" 2:N", b" 1:N"),
    lambda b: b.replace(b"/2 ", b"/1 "),
    lambda b: b[:-2],
    lambda b: b + b"@extra\nA\n+\nI\n",
    lambda b: b.replace(b"IIII", b" III"),
])
def test_invalid_records_abort_even_outside_probes(engine, tmp_path, mutate):
    paths = pair(tmp_path, [(read(SEQ[:50]), read(SEQ[100:151]))]*2, gz=False)
    paths[1].write_bytes(mutate(paths[1].read_bytes()))
    with pytest.raises(ValueError, match="invalid_fastq_pair"):
        windows.stream(paths, {b"T"*21}, lambda r: None)


def test_exact_observations_are_pair_aware_and_strand_aware(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "_CHUNK", 100)
    ref = SEQ[99:100]
    alt = b"T" if ref != b"T" else b"G"
    target = ("1", 100, ref.decode(), alt.decode())
    wild = SEQ[78:121]
    mutant = wild[:21]+alt+wild[22:]
    empty = read(b"N"*60)
    low = (mutant, b"I"*21 + b"!" + b"I"*21)
    reads = [(read(wild), read(windows.reverse(wild))), (read(windows.reverse(mutant)), empty),
             (read(mutant), read(wild)), (low, empty), (read(mutant[:-1]), empty)]
    with fasta(tmp_path, SEQ) as f:
        panel, rejects = review._panel(f, [target], {})
    assert rejects == {}
    counts, ambiguous, total = review._tally(pair(tmp_path, reads), panel)
    assert total == len(reads)
    assert counts[target] == {ref.decode(): 1, alt.decode(): 1}
    assert ambiguous[target] == 1


def test_indel_and_tandem_repeat_and_repeated_flank(engine, tmp_path):
    ref = SEQ[99:100]
    right = SEQ[100:121]
    insertion = ("1", 100, ref.decode(), (ref+b"ACG").decode())
    repeat = ("1", 100, ref.decode(), (ref+right).decode())
    with fasta(tmp_path, SEQ) as f:
        panel, rejects = review._panel(f, [insertion, repeat], {})
    assert rejects[repeat] == "ambiguous_allele_window"
    counts, _, _ = review._tally(pair(tmp_path, [(read(SEQ[78:100]+b"ACG"+right), read(b"N"*52))]), panel)
    assert counts[insertion] == {insertion[-1]: 1}
    with fasta(tmp_path, SEQ+windows.reverse(right)) as f:
        panel, rejects = review._panel(f, [insertion], {})
    assert rejects[insertion] == "nonunique_flank"


@pytest.mark.parametrize("build", ["GRCh37", "GRCh38"])
def test_tandem_tract_requires_matching_build_reference_and_both_unique_flanks(
        engine, tmp_path, monkeypatch, build):
    from genomi.active_genome_index import repeat_windows
    # The requested assembly alone determines which candidate span to use.
    monkeypatch.setattr(repeat_windows, "_SIMPLE", (("HTT", "1", 61, 201, b"CAG", 19),))
    start = 60 if build == "GRCh37" else 200
    sequence = SEQ[:start] + b"CAG"*19 + SEQ[start:]
    for reference, expected in [(SEQ, "reference_mismatch"), (sequence, "ready"),
                                (sequence + windows.reverse(SEQ[start:start + 21]), "nonunique_flank")]:
        with fasta(tmp_path, reference) as f:
            probes = repeat_windows.prepare(f, build)
            review._panel(f, [], {}, probes)
        assert probes[1].state == expected
        assert probes[1].start == start + 1
