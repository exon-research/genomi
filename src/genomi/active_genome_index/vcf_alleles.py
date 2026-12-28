"""VCF REF and ALT syntax shared by sample readers and sites-only annotations."""

import re

_SEQUENCE = re.compile(r"[ACGTNacgtn]+")
_SYMBOLIC = re.compile(r"<[^,<>\s]+>")
# VCF 4.5 section 1.4.7. A mate can name a reference contig or an
# assembly contig in brackets. Colons are legal inside the name too.
_CONTIG = r"(?![*=])[A-Za-z0-9!#$%&*+./:;=?@^_|~-]+"
_MATE = re.compile(rf"([\[\]])(?:{_CONTIG}|<{_CONTIG}>):[0-9]+\1")


def _other_alt(value: str) -> bool:
    """Accept symbolic, spanning deletion, single and paired breakend forms."""
    if value == "*" or _SYMBOLIC.fullmatch(value):
        return True
    if value.startswith(".") or value.endswith("."):
        return bool(
            _SEQUENCE.fullmatch(value[1:] if value.startswith(".") else value[:-1])
        )
    match = _MATE.search(value)
    if match and match.start() == 0:
        return bool(_SEQUENCE.fullmatch(value[match.end() :]))
    if match and match.end() == len(value):
        return bool(_SEQUENCE.fullmatch(value[: match.start()]))
    return False


def validate_alleles(ref: str, alt: str) -> None:
    """Check every ALT slot before interpreting a genotype or annotation index."""
    if not _SEQUENCE.fullmatch(ref) or (
        alt != "."
        and any(
            not _SEQUENCE.fullmatch(a) and not _other_alt(a) for a in alt.split(",")
        )
    ):
        raise ValueError("Invalid VCF REF or ALT field.")
