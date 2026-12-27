"""Check local chromosome sequences before resolving interior reference calls."""

from __future__ import annotations

import gzip
import hashlib
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..coordinates import chromosome_key
from ..runtime.primary_sequences import PRIMARY


class ReferenceSequenceError(ValueError):
    """The supplied FASTA cannot support the requested assembly."""


@dataclass
class PrimaryReference:
    """Per-read FASTA evidence. Stream the actual sequence without trusting a sidecar index."""

    path: Path
    build: str
    verified: dict[str, str] = field(default_factory=dict, init=False)

    def _check(self, key: str, bases: bytearray) -> None:
        length, expected = PRIMARY[self.build][key]
        if (
            len(bases) != length
            or hashlib.md5(bases, usedforsecurity=False).hexdigest() != expected
        ):
            raise ReferenceSequenceError(
                f"Chromosome {key} does not match {self.build}."
            )
        self.verified[key] = expected

    def sequences(self, wanted: set[str]) -> Iterator[tuple[str, bytearray]]:
        """Validate a complete primary contig before using any base from it.

        Missing chromosomes are allowed for split references. A duplicate name,
        including an alias, invalidates the read. Callers must consume to EOF
        before returning any results.
        """
        catalog = PRIMARY.get(self.build)
        if not catalog:
            raise ReferenceSequenceError("Unsupported FASTA assembly.")
        self.verified.clear()
        try:
            if not self.path.is_file():
                raise ReferenceSequenceError("Supply a readable local FASTA file.")
            with self.path.open("rb") as raw:
                compressed = raw.peek(2)[:2] == b"\x1f\x8b"
                with gzip.GzipFile(fileobj=raw) if compressed else raw as stream:
                    key = None
                    bases = bytearray()
                    seen = set()
                    found_header = False
                    for line in stream:
                        if line.startswith(b">"):
                            if key:
                                self._check(key, bases)
                                yield key, bases
                                bases = bytearray()
                            fields = line[1:].split(None, 1)
                            if not fields:
                                raise ReferenceSequenceError(
                                    "Missing FASTA sequence name."
                                )
                            found_header = True
                            name = chromosome_key(fields[0].decode("ascii"))
                            key = name if name in catalog and name in wanted else None
                            if key:
                                if key in seen:
                                    raise ReferenceSequenceError(
                                        f"More than one FASTA entry for chromosome {key}."
                                    )
                                seen.add(key)
                        elif key:
                            bases.extend(line.rstrip(b"\r\n").upper())
                            if len(bases) > catalog[key][0]:
                                raise ReferenceSequenceError(
                                    f"Chromosome {key} exceeds its {self.build} length."
                                )
                        elif not found_header and line.strip():
                            raise ReferenceSequenceError("Expected a FASTA header.")
                    if key:
                        self._check(key, bases)
                        yield key, bases
                    if not self.verified:
                        raise ReferenceSequenceError(
                            "No requested primary chromosome found in the FASTA file."
                        )
        except (OSError, UnicodeError, EOFError, zlib.error) as exc:
            raise ReferenceSequenceError(
                "Could not read the local FASTA file."
            ) from exc
