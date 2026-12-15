"""Bounded, per-selection ClinVar projections in the private output manifest."""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...runtime.external import file_metadata, read_manifest, utc_now
from ...runtime.file_digests import fingerprint
from ...runtime.private_storage import atomic_write_private_json, atomic_write_private_text, refuse_symlink
from .allele_evidence import Allele
from .clinvar_files import match_checksum, match_manifest
from .constants import CANDIDATE_RULE_SET_VERSION

_MAX_SELECTIONS = 8
_MAX_STORED_BYTES = 16 * 1024 * 1024
Record = dict[str, Any]


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Projection:
    alleles: list[Allele]
    evidence_sha256: str | None
    display: str


class CandidateCache:
    """Keep every selected dependency, even for candidates beyond the display limit."""

    def __init__(
        self, matches: Path, provenance: Record, db: Path | None, output: Path, selection: Record,
    ) -> None:
        self.output = output
        self.path = Path(f"{output}.genomi-manifest.json")
        self.matches = matches
        self.stamp = fingerprint(matches.resolve(strict=True))
        refuse_symlink(output)
        refuse_symlink(self.path)
        checksum = provenance["output_sha256"] if provenance.get("sample_input_id") else match_checksum(matches, None)
        self.base = {
            "step": "extract_clinvar_candidates",
            "rule_set_version": CANDIDATE_RULE_SET_VERSION,
            "input": {**file_metadata(matches), "sha256": checksum},
            "match_manifest_sha256": _digest(provenance),
            "evidence_db": str(db) if db is not None else None,
            "output": str(output),
        }
        self.selection = selection
        self.key = _digest([self.base, selection])
        saved = read_manifest(self.path)
        self.entries: list[Record] = []
        if isinstance(saved, dict) and all(saved.get(k) == v for k, v in self.base.items()):
            entries = saved.get("projections")
            if isinstance(entries, list):
                self.entries = [item for item in entries if isinstance(item, dict) and isinstance(item.get("data"), str)]

    def _check_matches(self) -> None:
        if (self.stamp != fingerprint(self.matches.resolve(strict=True))
                or self.base["match_manifest_sha256"] != _digest(match_manifest(self.matches))):
            raise RuntimeError("ClinVar matches changed during candidate extraction.")

    def lookup(self) -> Projection | None:
        entry = next((item for item in self.entries if item.get("key") == self.key), None)
        if entry is None:
            return None
        try:
            data = entry["data"]
            evidence = entry["evidence_sha256"]
            if _digest([self.key, evidence, data]) != entry["sha256"]:
                return None
            keys, display = zlib.decompress(base64.b64decode(data, validate=True)).decode().split("\n", 1)
            return Projection([tuple(row) for row in json.loads(keys)], evidence, display)
        except (KeyError, ValueError, TypeError, zlib.error):
            return None

    def restore(self, projection: Projection) -> Record:
        self._check_matches()
        payload = json.loads(projection.display)
        if not self.output.is_file() or self.output.read_bytes() != projection.display.encode():
            self.entries.sort(key=lambda entry: entry.get("key") != self.key)
            self._publish(projection.display, payload["summary"])
        payload["manifest_path"] = str(self.path)
        payload["status"] = "cached"
        return payload

    def store(self, payload: Record, alleles: list[Allele], evidence_sha256: str | None) -> None:
        self._check_matches()
        display = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
        packed = json.dumps(alleles, separators=(",", ":")) + "\n" + display
        data = base64.b64encode(zlib.compress(packed.encode(), level=1)).decode()
        latest = {
            "key": self.key,
            "evidence_sha256": evidence_sha256,
            "data": data,
            "sha256": _digest([self.key, evidence_sha256, data]),
        }
        retained = []
        size = 0
        for item in [latest, *(item for item in self.entries if item.get("key") != self.key)]:
            if len(retained) >= _MAX_SELECTIONS or size + len(item["data"]) > _MAX_STORED_BYTES:
                break
            size += len(item["data"])
            retained.append(item)
        self.entries = retained
        self._publish(display, payload["summary"])
        payload["manifest_path"] = str(self.path)

    def _publish(self, display: str, summary: Record) -> None:
        atomic_write_private_text(self.output, display)
        atomic_write_private_json(self.path, {
            **self.base, **self.selection, "created_at_utc": utc_now(),
            "output_metadata": file_metadata(self.output), "summary": summary,
            "projections": self.entries,
        })
