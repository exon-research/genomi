"""Direct measurements at depth-limited reference anchors, including those outside a panel."""

from itertools import groupby

from ..runtime.parameters.observations import READ_DEPTH
from .depth_storage import depth_rows
from .genome_tracks import BLOCK, summaries
from .retained_windows import ProjectedWindow


def measure(db, sites):
    tracks = [t["member"] for t in summaries(db) if t["state"] == "observed"]
    if not tracks:
        return _fragment_depths(db, sites)
    if len(tracks) != 1:
        return []
    member, = tracks
    window = ProjectedWindow(db, member)
    measurements = []
    for chrom, pos in sorted(set(sites)):
        key = chrom.removeprefix("chr")
        if pos < 1:
            continue
        point = next(window.interval(key, pos, pos))
        if point is None:
            continue
        depth = point["q20_depth"]
        if point["saturated"]:
            state = "saturated_channel"
        elif point["low_or_unknown_mapping_quality"]:
            state = "ambiguous_mapping"
        elif depth < READ_DEPTH.value():
            state = "insufficient_site_depth"
        else:
            state = "meets_depth_only"
        measurements.append(dict(chrom=chrom, pos=pos, member=member, q20_depth=depth, state=state))
    return measurements


def _fragment_depths(db, sites):
    """Use stored alignment runs for depth only. A missing run is unknown."""
    if not db.execute("select 1 from sqlite_master where name='agi_depth_blocks'").fetchone():
        return []
    members = db.execute("select distinct member from agi_depth_blocks limit 2").fetchall()
    if len(members) != 1:
        return []
    results = []
    keys = sorted({(chrom, pos) for chrom, pos in sites if pos > 0})
    for (chrom, _), group in groupby(keys, lambda s: (s[0], (s[1] - 1) // BLOCK)):
        positions = [pos for _, pos in group]
        runs = depth_rows(db, chrom, positions[0], positions[-1])
        current = next(runs, None)
        for pos in positions:
            while current and current["end"] < pos:
                current = next(runs, None)
            if current and current["pos"] <= pos:
                depth = current["depth"]
                results.append(dict(chrom=chrom, pos=pos, member=current["member"],
                                    fragment_depth=depth, state="meets_depth_only" if
                                    depth >= READ_DEPTH.value() else "insufficient_site_depth"))
    return results
