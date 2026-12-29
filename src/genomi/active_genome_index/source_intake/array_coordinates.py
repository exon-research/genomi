"""Resolve consumer array coordinate declarations before single or grouped intake."""

from collections.abc import Iterable
from itertools import takewhile
from pathlib import Path
import re

from ...runtime.static_dependencies import infer_genome_build_from_metadata
from ..text_io import _open_text_source

# Recognize assembly fields in provider headers without interpreting an
# unrelated annotation version such as "dbSNP build 151" as coordinates.
_ASSEMBLY_FIELD = re.compile(
    r"(?:(?:^|(?<![a-z0-9])(?:human|genome|reference|ncbi|based on|uses|using)[ _-]+)(?:assembly(?:[ _-]+build)?|build)"
    r"(?![a-z])\s*(?:is\b|[:=_-])?|^(?:reference(?:info|[ _-]+genome)?|coordinates|genome)\s*[:=])\s*",
    re.I,
)
_BUILD_ALIAS = re.compile(r"(?<![a-z0-9])(grch|ncbi|hg)[ :=_-]*([0-9]{2})(?![a-z0-9])", re.I)
_BUILD_NUMBER = re.compile(r"(?:(?:grch|ncbi|v)\s*)?([0-9]+)(?![a-z0-9])", re.I)
_BUILD_ALTERNATIVE = re.compile(r"\s*(?:or|and|/|,)\s*v?([0-9]{2})\b", re.I)
_FAMILY_FINDER_BUILD = re.compile(r"(?:^|[_-])autosomal[_-]o([0-9]+)(?:[-_.]|$)", re.I)


def _named_build(label: str) -> str | None:
    try:
        return infer_genome_build_from_metadata(["##reference=" + label])
    except ValueError as exc:
        if str(exc) == "conflicting_genome_build":
            raise
        raise ValueError("unsupported_array_genome_build") from exc


def declared_array_build(comments: Iterable[str], filenames: tuple[str, ...]) -> str | None:
    builds = set()
    for comment in comments:
        text = _BUILD_ALIAS.sub(
            lambda match: ("hg" if match[1].lower() == "hg" else "GRCh") + match[2],
            comment.lstrip("# ").strip(),
        )
        if re.search(r"\b(?:T2T|CHM13)\b", text, re.I):
            raise ValueError("unsupported_array_genome_build")
        if name := _named_build(text):
            builds.add(name)
        for field in _ASSEMBLY_FIELD.finditer(text):
            value = text[field.end():].lstrip(" \t\"'")
            if number := _BUILD_NUMBER.match(value):
                builds.add("GRCh" + number[1])
                if other := _BUILD_ALTERNATIVE.match(value, number.end()):
                    builds.add("GRCh" + other[1])
            elif not value or not _named_build(value.split()[0]):
                raise ValueError("unsupported_array_genome_build")
    for name in filenames:
        builds.update("GRCh" + number for number in _FAMILY_FINDER_BUILD.findall(name))
    if len(builds) > 1:
        raise ValueError("conflicting_genome_build")
    return next(iter(builds), None)


def full_header_build(path: Path, member: str | None, filenames: tuple[str, ...]) -> str | None:
    # A commented column header can identify the vendor before the rest
    # of the comments establish the assembly. Stream to the first data row.
    with _open_text_source(path, member_name=member) as stream:
        lines = (line.removeprefix("\ufeff") for line in stream)
        comments = takewhile(lambda line: not line.strip() or line.startswith("#"), lines)
        return declared_array_build(comments, filenames)


def array_build(requested: str, declared: str | None) -> tuple[str, str]:
    from ...runtime.liftover import build_spellings

    label = (requested or "auto").strip().lower()
    if declared not in (None, "GRCh37") or (label != "auto" and label not in build_spellings("GRCh37")):
        raise ValueError("unsupported_array_genome_build")
    if declared:
        return declared, "declared"
    return "GRCh37", "assumed" if label == "auto" else "explicit"
