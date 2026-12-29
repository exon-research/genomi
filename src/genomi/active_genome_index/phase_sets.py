"""Local per-copy constraints from VCF phase annotations."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .anchor_calls import AnchorCall


# Member numbers are nonnegative. Standalone and primary calls share one
# local namespace distinct from every supplement, even for implicit phase.
PRIMARY_PHASE = -1
Copy = tuple[int, str, str, int]
Phase = tuple[Copy | None, ...]


def _phase_tokens(value: str | None) -> list[str] | None:
    """Missingness is per token. A PSL name such as '..' is a literal label."""
    if not value:
        return None
    tokens = value.split(",")
    return tokens if any(token not in ("", ".") for token in tokens) else None


def text_phase_sets(header: Iterable[str]) -> bool | None:
    """Only opt into opaque PS IDs on a single explicit scalar String declaration."""
    from .indexed_vcf import format_declarations

    return ps_declaration(format_declarations(header).get("PS", ("1", "Integer")))


def ps_declaration(value: tuple[str, str] | None) -> bool | None:
    """True for opaque labels, False for integer IDs, None if ambiguous."""
    if value == ("1", "String"):
        return True
    if value == ("1", "Integer"):
        return False
    return None


def phase_links(
    genotype: str, sample: dict[str, str], *, text_ps: bool | None = False, member: int | None = PRIMARY_PHASE,
) -> Phase | None:
    """Return only copy identities comparable within this sample and contig.

    VCF 4.5 sections GT, PS and PSL. This is a local consistency check.
    It does not traverse a derivative chromosome or infer phase.
    """
    if member is None or "|" not in genotype or _phase_tokens(sample.get("PSO")):
        return None
    leading = genotype.startswith(("/", "|"))
    gt = genotype[1:] if leading else genotype
    ps = sample.get("PS")
    names = _phase_tokens(sample.get("PSL"))
    if names:
        # PS and PSL are mutually exclusive. Repeated labels and PSO may
        # describe a rearrangement rather than matching copies at an anchor.
        if ps not in (None, "", "."):
            return None
        signs = [c for c in gt if c in "/|"]
        if len(names) != 1 + len(signs):
            return None
        first = genotype[0] if leading else ("/" if "/" in gt else "|")
        links = []
        used = set()
        for sign, name in zip([first, *signs], names, strict=True):
            if name in ("", "."):
                links.append(None)
                continue
            if sign != "|" or name in used:
                return None
            used.add(name)
            links.append((member, "PSL", name, 0))
        return tuple(links)
    if "/" in genotype or "|" not in gt:
        return None
    if ps is None:
        # FORMAT with a truncated sample value is different from an
        # implicit phase set in a record without PS/PSL fields.
        if "PSL" in sample:
            return None
        ps = ""
    elif text_ps is None:
        return None
    elif text_ps:
        # Some writers explicitly declare PS as a string. Keep the literal
        # token, including leading zeroes. Never parse an identifier as a
        # position or connect it to implicit, integer or per-copy labels.
        if ps in ("", ".") or not ps.isprintable() or any(c.isspace() or c in ",:" for c in ps):
            return None
        return tuple((member, "PS:String", ps, slot) for slot in range(1 + gt.count("|")))
    else:
        value = ps.removeprefix("+")
        if not value.isascii() or not value.isdecimal():
            return None
        ps = value.lstrip("0") or "0"
        if len(ps) > 10 or int(ps) > 2**31 - 1:
            return None
    return tuple((member, "PS", ps, slot) for slot in range(1 + gt.count("|")))


def diploid_links(
    gt: str, sample: dict[str, str], *, text_ps: bool | None = False, member: int | None = PRIMARY_PHASE,
) -> Phase | None | Literal["unsupported_phase"]:
    """Distinguish an independent diploid call from unsupported annotations."""
    links = phase_links(gt, sample, text_ps=text_ps, member=member)
    if not links and (
        (member is None and "|" in gt)
        or _phase_tokens(sample.get("PSO"))
        or _phase_tokens(sample.get("PSL"))
        or ("|" in gt and "/" not in gt and sample.get("PS") not in (None, "", "."))
    ):
        return "unsupported_phase"
    return links


def diploid_orientations(
    phases: Iterable[Phase | None],
    *,
    slot_constraints: Iterable[tuple[int, int, int]] = (),
) -> tuple[list[int], list[int]]:
    """Return a root row and GT slot offset for each call in one sample and contig.

    A shared label fixes the XOR of two slot orders. Each additional (i, j,
    flip) requires rows i and j to align (0) or swap (1) their GT slots.
    Union by size keeps paths short even for long chains of PSL bridges.
    Contradictions give offset -1 throughout just that component.
    """
    first: dict[Copy, tuple[int, int]] = {}
    parents: list[int] = []
    offsets: list[int] = []
    sizes: list[int] = []
    conflicts: list[bool] = []

    def root(i: int) -> int:
        j = parents[i]
        if i != j:
            parents[i] = root(j)
            offsets[i] ^= offsets[j]
        return parents[i]

    def join(i: int, j: int, flip: int) -> None:
        a, b = root(i), root(j)
        delta = flip ^ offsets[i] ^ offsets[j]
        if a == b:
            conflicts[a] |= bool(delta)
            return
        if sizes[a] > sizes[b]:
            a, b = b, a
        parents[a] = b
        offsets[a] = delta
        sizes[b] += sizes[a]
        conflicts[b] |= conflicts[a]

    for i, phase in enumerate(phases):
        parents.append(i)
        offsets.append(0)
        sizes.append(1)
        conflicts.append(False)
        for slot, name in enumerate(phase or ()):
            if name is None:
                continue
            j, other = first.setdefault(name, (i, slot))
            if i != j:
                join(i, j, slot ^ other)
    for i, j, flip in slot_constraints:
        join(i, j, flip)

    # Finish compressing paths before replacing any offset with a sentinel.
    for i in range(len(parents)):
        root(i)
    for i, group in enumerate(parents):
        if conflicts[group]:
            offsets[i] = -1
    return parents, offsets


def relative_phase(left: list[Phase], right: list[Phase]) -> str | None:
    """Compare phased diploid rows aligned with their allele of interest first at each locus."""
    if not left or not right:
        return None
    # Duplicate rows at one marker describe the same effect copy in every phase set.
    constraints = [(0, i, 0) for i in range(1, len(left))]
    constraints.extend((len(left), len(left) + i, 0) for i in range(1, len(right)))
    groups, flips = diploid_orientations([*left, *right], slot_constraints=constraints)
    if -1 in flips:
        return "conflicting"
    if groups[0] != groups[-1]:
        return None
    return "cis" if flips[0] == flips[-1] else "trans"


def _fits(
    copies: frozenset[Copy], options: dict[Copy, set[str]], genotype: tuple[str, ...]
) -> bool:
    """Find distinct GT slots for the names that actually occur together.

    An augmenting path can move a previous name to another compatible slot.
    The matching only tests feasibility. Never expose it as inferred phase.
    """
    assigned: dict[int, Copy] = {}
    for name in sorted(copies, key=lambda x: len(options[x])):
        queue = deque([name])
        previous: dict[Copy, tuple[int, Copy]] = {}
        visited = set()
        while queue:
            copy = queue.popleft()
            for i, allele in enumerate(genotype):
                if i in visited or allele not in options[copy]:
                    continue
                visited.add(i)
                if i in assigned:
                    previous[assigned[i]] = (i, copy)
                    queue.append(assigned[i])
                    continue
                # Move the chain of assignments back to the new name.
                while copy != name:
                    assigned[i] = copy
                    i, copy = previous[copy]
                assigned[i] = name
                break
            else:
                continue
            break
        else:
            return False
    return True


def _consistent(
    groups: set[frozenset[Copy]],
    options: dict[Copy, set[str]],
    genotype: tuple[str, ...],
) -> bool:
    """The same name must work in all its records simultaneously."""
    memberships = defaultdict(list)
    for group in groups:
        if not _fits(group, options, genotype):
            return False
        for name in group:
            if len(group) > 1 and len(options[name]) > 1:
                memberships[name].append(group)

    # A complete PS, an unlinked name or a fixed allele needs no search.
    # For overlapping partial PSL lists, constrain only their shared names.
    shared = {key for key, rows in memberships.items() if len(rows) > 1}
    choices = options.copy()

    def priority(key: Copy) -> tuple[int, int, Copy]:
        return len(options[key]), -len(memberships[key]), key

    for root in sorted(shared, key=priority):
        if root not in shared:
            continue
        shared.remove(root)
        # Resolve disconnected sets independently. Visit adjacent names
        # first so a long chain of two-copy links constrains the next step.
        component = [root]
        for key in component:
            neighbours = set().union(*memberships[key]) & shared
            shared.difference_update(neighbours)
            component.extend(sorted(neighbours, key=priority))
        remaining = [iter(sorted(options[component[0]]))]
        while remaining:
            key = component[len(remaining) - 1]
            base = next(remaining[-1], None)
            if base is None:
                choices[key] = options[key]
                remaining.pop()
                continue
            choices[key] = {base}
            if all(_fits(g, choices, genotype) for g in memberships[key]):
                if len(remaining) == len(component):
                    break
                remaining.append(iter(sorted(options[component[len(remaining)]])))
        else:
            return False
    return True


def constrained_copies(
    calls: list[AnchorCall], genotype: tuple[str, ...]
) -> dict[Copy, str] | None:
    """Check the supplied local phase constraints and return only forced alleles.

    A zero on a split row excludes *all* ALTs declared on that row. Several
    exclusions may leave no place for an ALT even if each dosage is legal.
    Names in unrelated sets do not imply different copies.
    """
    options: dict[Copy, set[str]] = {}
    groups = set()
    for call in calls:
        if not call.phase:
            continue
        groups.add(frozenset(k for k in call.phase if k is not None))
        other = set(genotype).difference(call.alts)
        for key, base in zip(call.phase, call.bases, strict=True):
            if key is None:
                continue
            values = options.setdefault(key, set(genotype))
            values.intersection_update(other if base == call.ref else (base,))
            if not values:
                return None
    if not _consistent(groups, options, genotype):
        return None
    return {
        key: next(iter(values)) for key, values in options.items() if len(values) == 1
    }
