"""Portable exact seed filter for installations without the native extension."""
import re

_DNA = re.compile(rb"[ACGTNUacgtnu.-]+")
_QUALITY = re.compile(rb"[!-~]+")


def compile(keys):
    return dict.fromkeys(keys, 0)


def census(index, seq):
    seq = seq.upper()
    for pos in range(len(seq) - 20):
        k = seq[pos:pos + 21]
        if k in index:
            index[k] = min(2, index[k] + 1)


def counts(index):
    return bytes(index.values())


def _record(data, offset, final, direction):
    fields = []
    for i in range(4):
        end = data.find(b"\n", offset)
        if end < 0:
            if not final:
                return None
            if i < 3:
                raise ValueError("invalid_fastq_pair")
            end = len(data)
        fields.append(data[offset:end].removesuffix(b"\r"))
        offset = min(len(data), end + 1)
    head, seq, plus, qual = fields
    name, *comments = re.split(rb"[ \t]+", head)
    if name.endswith((b"/1", b"/2")):
        if not name.endswith(direction):
            raise ValueError("invalid_fastq_pair")
        name = name[:-2]
    if comments and comments[0].startswith((b"1:", b"2:")) and not comments[0].startswith(direction):
        raise ValueError("invalid_fastq_pair")
    if (not name.startswith(b"@") or len(name) < 2 or not plus.startswith(b"+") or len(seq) != len(qual)
            or not _DNA.fullmatch(seq) or not _QUALITY.fullmatch(qual)):
        raise ValueError("invalid_fastq_pair")
    return offset, name, seq, qual


def pairs(index, left, right, final1, final2):
    a = b = total = 0
    hits = []
    while a < len(left) and b < len(right):
        r1 = _record(left, a, final1, b"1")
        r2 = _record(right, b, final2, b"2")
        if not r1 or not r2:
            break
        if r1[1] != r2[1]:
            raise ValueError("invalid_fastq_pair")
        a, b = r1[0], r2[0]
        total += 1
        if any(seq[i:i+21] in index for seq in (r1[2].upper(), r2[2].upper()) for i in range(len(seq)-20)):
            hits.append((*r1[2:], *r2[2:]))
    return a, b, total, hits
