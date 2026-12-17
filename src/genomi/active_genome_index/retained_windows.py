"""Member-bound, bounded reads of retained evidence. No original-file fallback."""

from collections import Counter
from functools import lru_cache

from . import genome_tracks, read_capture
from .paired_windows import WIDTH, reverse


class ProjectedWindow:
    """Reuse adjacent targets' decoded blocks within a single reader operation."""

    def __init__(self, db, member):
        self.db = db
        self.member = member

        @lru_cache(maxsize=4)
        def block(chrom, start):
            row = db.execute(
                "select * from agi_genome_blocks where member=? and chrom=? and pos=?",
                (member, chrom, start),
            ).fetchone()
            return genome_tracks.decode(*row) if row else (b"", None)

        self.block = block

    def interval(self, chrom, start, end):
        for pos in range(start, end + 1):
            offset = (pos - 1) % genome_tracks.BLOCK
            ref, counts = self.block(chrom, pos - offset)
            if offset >= len(ref):
                yield None
                continue
            yield genome_tracks._point(pos, chr(ref[offset]), counts[:, offset].tolist())

    def spanning(self, panel_member, chrom, pos, ref, alt):
        """Compare exact anchored haplotypes, including unexpected tract lengths.

        The import panel tests only REF and ALT lengths. Re-examine all retained
        mates at this anchor before accepting a local sequence observation.
        """
        left = list(self.interval(chrom, pos - WIDTH, pos - 1))
        right = list(self.interval(chrom, pos + len(ref), pos + len(ref) + WIDTH - 1))
        if not all(left + right):
            return {}
        before, after = (''.join(p["reference"] for p in flank).encode() for flank in (left, right))
        counts = Counter()
        distinct = set()
        for payload, in self.db.execute(
            "select payload from agi_read_pairs where member=? and chrom=? and pos=?",
            (panel_member, chrom, pos),
        ):
            pair = read_capture._decode(payload)
            seen = set()
            for mate in ("r1", "r2"):
                bases = pair[mate].upper().encode()
                scores = pair[mate + "_quality"].encode()
                for seq, quality in ((bases, scores), (reverse(bases), scores[::-1])):
                    i = seq.find(before)
                    while i >= 0:
                        j = i + WIDTH
                        end = seq.find(after, j)
                        if end >= j and min(quality[j-1:end+1]) >= 63:
                            seen.add(seq[j:end].decode())
                        i = seq.find(before, i + 1)
            if seen == {ref}:
                distinct.add((pair["r1"].upper(), pair["r2"].upper()))
                counts["reference"] += 1
            elif seen:
                counts["alternate" if seen == {alt} else "other"] += 1
        return {"reference": counts["reference"], "distinct_sequences": len(distinct),
                "alternate": counts["alternate"], "other": counts["other"]}

    def span_summary(self, chrom, pos, ref):
        """Include zero-depth positions in the denominator of structural reviews."""
        histogram = Counter()
        mismatches = deleted = saturated = missing = 0
        for point, base in zip(self.interval(chrom, pos, pos + len(ref) - 1), ref):
            if point is None:
                missing += 1
                histogram[0] += 1
                continue
            histogram[point["q20_depth"]] += 1
            mismatches += point["reference"] != base
            saturated += point["saturated"]
            deleted = max(deleted, point["deleted_bases"])
        midpoint = (len(ref) + 1) // 2
        total = 0
        for depth in sorted(histogram):
            total += histogram[depth]
            if total >= midpoint:
                break
        return dict(reference_span=len(ref), minimum_depth=min(histogram), lower_median_depth=depth,
                    positions_at_depth_10=sum(v for k, v in histogram.items() if k >= 10),
                    maximum_deletions=deleted, missing_positions=missing,
                    reference_mismatches=mismatches, saturated_positions=saturated)
