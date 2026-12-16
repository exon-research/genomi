"""Count complete CFTR TG/poly-T tracts. A fragment is one observation, never a genotype."""

from collections import Counter
from dataclasses import dataclass, field
import re

from .paired_windows import WIDTH, reverse

# First TG in NC_000007.14 / .13, one-based. ClinVar RCV001009360.
_START = {"GRCh38": 117548607, "GRCh37": 117188661}
_REFERENCE = b"TG" * 11 + b"T" * 7
_PATTERN = re.compile(rb"((?:TG)+)(T+)")
_LEFT = WIDTH + 7


@dataclass
class Repeat:
    start: int
    left: bytes = b""
    right: bytes = b""
    state: str = "reference_unavailable"
    observations: Counter = field(default_factory=Counter)
    conflicts: int = 0
    low_quality: int = 0

    @property
    def seed(self):
        return self.left[:WIDTH]

    def observe(self, pair, min_phred):
        if self.state != "ready":
            return False
        found = weak = False
        seen = set()
        for seq, qual in (pair[:2], pair[2:]):
            seq = seq.upper()
            for bases, scores in ((seq, qual), (reverse(seq), qual[::-1])):
                i = bases.find(self.left)
                while i >= 0:
                    start = i + len(self.left)
                    end = bases.find(self.right, start)
                    if start < end <= start + 128:
                        found = True
                        if min(scores[i:end + len(self.right)]) >= 33 + min_phred:
                            seen.add(bases[start:end])
                        else:
                            weak = True
                    i = bases.find(self.left, i + 1)
        if len(seen) > 1:
            self.conflicts += 1
        elif seen:
            tract = seen.pop()
            match = _PATTERN.fullmatch(tract)
            key = (len(match[1]) // 2, len(match[2])) if match else (0, 0)
            self.observations[key] += 1
        elif weak:
            self.low_quality += 1
        return found

    def result(self):
        rows = [{"tg": tg, "poly_t": t, "pairs": n}
                for (tg, t), n in sorted(self.observations.items()) if tg]
        state = self.state
        if state == "ready":
            state = "observed" if rows else "no_informative_pair"
        return {
            "gene": "CFTR", "chrom": "7", "pos": self.start, "end": self.start + len(_REFERENCE) - 1,
            "state": state, "tracts": rows, "discordant_pairs": self.conflicts,
            "low_quality_pairs": self.low_quality, "other_pairs": self.observations[0, 0],
        }


def prepare(fasta, build):
    repeat = Repeat(_START[build])
    contigs = [name for name in fasta.references if name.removeprefix("chr") == "7"]
    i = repeat.start - 1
    if len(contigs) != 1 or fasta.get_reference_length(contigs[0]) < i + len(_REFERENCE) + WIDTH:
        return repeat
    seq = fasta.fetch(contigs[0], i - _LEFT, i + len(_REFERENCE) + WIDTH).upper().encode()
    if seq[_LEFT:-WIDTH] != _REFERENCE or not set(seq) <= set(b"ACGT"):
        repeat.state = "reference_mismatch"
        return repeat
    # The downstream seed also occurs outside CFTR. Require the unique
    # upstream seed AND an exact continuous match to both complete flanks.
    repeat.left, repeat.right = seq[:_LEFT], seq[-WIDTH:]
    repeat.state = "ready"
    return repeat
