"""Exact full-span observations on forward reference intervals, never genotypes."""

from collections import Counter
from dataclasses import dataclass, field
import re

from .paired_windows import WIDTH, reverse

_START = {"GRCh38": 117548607, "GRCh37": 117188661}
_REFERENCE = b"TG" * 11 + b"T" * 7
_PATTERN = re.compile(rb"((?:TG)+)(T+)")
_MAX_TRACT = 128
CFTR_LEFT = WIDTH + 7

# One-based, forward reference. See docs/targeted-read-review.md for the
# coordinates, reference checks, and limitations of the exact-window method.
# gene, chromosome, GRCh37 start, GRCh38 start, motif, reference units
_SIMPLE = (
    ("UGT1A1", "2", 234668881, 233760235, b"TA", 6),  # A(TA)nTAA
    ("ATXN7", "3", 63898362, 63912686, b"CAG", 10),
    ("HTT", "4", 3076604, 3074877, b"CAG", 19),
    ("C9ORF72", "9", 27573527, 27573529, b"GGCCCC", 3),
    ("PABPN1", "14", 23790682, 23321473, b"GCG", 6),
    ("CACNA1A", "19", 13318673, 13207859, b"CTG", 13),
    ("DMPK", "19", 46273463, 45770205, b"CAG", 20),
)


@dataclass(eq=False)
class Repeat:
    gene: str
    chrom: str
    start: int
    reference: bytes
    motif: bytes = b""
    left: bytes = b""
    right: bytes = b""
    state: str = "reference_unavailable"
    observations: Counter = field(default_factory=Counter)
    conflicts: int = 0
    low_quality: int = 0
    other: int = 0

    @property
    def seeds(self):
        # CFTR's downstream seed also occurs elsewhere. Require a unique
        # upstream seed and a continuous match to both complete flanks.
        return (self.left, self.right) if self.motif else (self.left[:WIDTH],)

    def spanning_reads(self, pair):
        """Yield the joint tract and aligned quality window on each complete match."""
        for mate, (seq, qual) in enumerate((pair[:2], pair[2:])):
            seq = seq.upper()
            for strand, (bases, scores) in enumerate(((seq, qual), (reverse(seq), qual[::-1]))):
                i = bases.find(self.left)
                while i >= 0:
                    start = i + len(self.left)
                    end = bases.find(self.right, start)
                    if start < end <= start + _MAX_TRACT:
                        yield mate, strand, bases[start:end], scores[i:end + len(self.right)]
                    i = bases.find(self.left, i + 1)

    def observe(self, pair, min_phred):
        if self.state != "ready":
            return False
        found = weak = False
        seen = set()
        for _, _, tract, scores in self.spanning_reads(pair):
            found = True
            if min(scores) >= 33 + min_phred:
                seen.add(tract)
            else:
                weak = True
        if len(seen) > 1:
            self.conflicts += 1
        elif seen:
            tract = seen.pop()
            if self.motif:
                units = len(tract) // len(self.motif)
                if tract == self.motif * units:
                    self.observations[units] += 1
                else:
                    self.other += 1
            elif match := _PATTERN.fullmatch(tract):
                self.observations[len(match[1]) // 2, len(match[2])] += 1
            else:
                self.other += 1
        elif weak:
            self.low_quality += 1
        return found

    def target(self):
        data = {"gene": self.gene, "chrom": self.chrom, "pos": self.start,
                "end": self.start + len(self.reference) - 1}
        if self.motif:
            data["motif"] = self.motif.decode()
        return data

    def result(self):
        rows = []
        for key, n in sorted(self.observations.items()):
            counts = {"units": key} if self.motif else {"tg": key[0], "poly_t": key[1]}
            rows.append({**counts, "pairs": n})
        state = self.state
        if state == "ready":
            state = "observed" if rows else "no_informative_pair"
        return {
            **self.target(), "state": state, "tracts": rows, "discordant_pairs": self.conflicts,
            "low_quality_pairs": self.low_quality, "other_pairs": self.other,
        }


def targets(build):
    yield Repeat("CFTR", "7", _START[build], _REFERENCE)
    for gene, chrom, p37, p38, motif, count in _SIMPLE:
        yield Repeat(gene, chrom, p38 if build == "GRCh38" else p37, motif * count, motif)


def prepare(fasta, build):
    repeats = list(targets(build))
    for repeat in repeats:
        contigs = [name for name in fasta.references if name.removeprefix("chr") == repeat.chrom]
        i = repeat.start - 1
        end = i + len(repeat.reference)
        left = WIDTH if repeat.motif else CFTR_LEFT
        if len(contigs) != 1 or i < left or fasta.get_reference_length(contigs[0]) < end + WIDTH:
            continue
        seq = fasta.fetch(contigs[0], i - left, end + WIDTH).upper().encode()
        if (seq[left:-WIDTH] != repeat.reference or not set(seq) <= set(b"ACGT")
                or (repeat.gene == "UGT1A1" and (seq[left-1:left] != b"A" or seq[-WIDTH:][:3] != b"TAA"))):
            repeat.state = "reference_mismatch"
            continue
        repeat.left, repeat.right = seq[:left], seq[-WIDTH:]
        repeat.state = "ready"
    return repeats


def validate(panel, build):
    """A reported count must be possible on this assembly and within the pair budget."""
    expected = list(targets(build))
    rows = [panel["repeat"]]
    if "short_repeats" in panel:
        rows.extend(panel["short_repeats"])
    else:
        expected = expected[:1]
    for repeat, row in zip(expected, rows, strict=True):
        state = row["state"]
        if (any(row[key] != value for key, value in repeat.target().items())
                or state not in {"observed", "no_informative_pair", "reference_unavailable",
                                 "reference_mismatch", "nonunique_flank"}):
            raise ValueError("invalid_repeat_target")
        tracts = row["tracts"]
        if not isinstance(tracts, list) or bool(tracts) != (state == "observed"):
            raise ValueError("invalid_repeat_observation")
        seen = set()
        counts = [row[k] for k in ("low_quality_pairs", "discordant_pairs", "other_pairs")]
        for tract in tracts:
            key = (tract["units"],) if repeat.motif else (tract["tg"], tract["poly_t"])
            if (any(type(n) is not int or n < 1 for n in key) or key in seen or not tract["pairs"]
                    or (len(repeat.motif) * key[0] if repeat.motif else 2 * key[0] + key[1]) > _MAX_TRACT):
                raise ValueError("invalid_repeat_observation")
            seen.add(key)
            counts.append(tract["pairs"])
        if (any(type(n) is not int or n < 0 for n in counts) or sum(counts) > panel["read_pair_count"]
                or (sum(counts) and state not in {"observed", "no_informative_pair"})):
            raise ValueError("invalid_repeat_observation")
    return rows
