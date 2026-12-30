"""Store and verify resumable PRS panel rows, including their sample order."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter

from . import tabix_range

STATE_FOUND = "found"
STATE_NOT_IN_PANEL = "not_in_panel"
STATE_OUTSIDE_PANEL_SCOPE = "outside_panel_scope"


def _checksum(
    digest: str, index: int, name: str, ref: str | None = None,
    alt: str | None = None, dosages: bytes | None = None,
) -> bytes:
    # Bind each row to its score sites in the same transaction as the data.
    # An interrupted import must verify its partial rows before resuming.
    checksum = hashlib.sha256(json.dumps([digest, index, name, ref, alt]).encode())
    if dosages is not None:
        checksum.update(dosages)
    return checksum.digest()


def store_or_check_samples(connection: sqlite3.Connection, digest: str, sample_ids: list[str], source: str) -> None:
    if not sample_ids or not _unique_samples(sample_ids):
        raise tabix_range.TabixRangeError("panel VCF requires a unique ID for every sample")
    stored = [str(row[0]) for row in connection.execute("select sample_id from samples order by sample_index")]
    if not stored:
        connection.executemany(
            "insert into samples(sample_index, sample_id, checksum) values (?, ?, ?)",
            ((i, name, _checksum(digest, i, name)) for i, name in enumerate(sample_ids)),
        )
        connection.commit()
        return
    if stored != sample_ids:
        raise tabix_range.TabixRangeError(f"panel sample order differs between chromosome files at {source}")


def create_tables(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        create table if not exists samples (
          sample_index integer primary key,
          sample_id text not null,
          checksum blob not null
        );
        create table if not exists variants (
          variant_index integer primary key,
          state text not null,
          ref text,
          alt text,
          dosages blob,
          checksum blob not null
        );
        """
    )


def store(connection: sqlite3.Connection, digest: str, rows: list[tuple[int, str, str | None, str | None, bytes | None]]) -> None:
    connection.executemany(
        "insert or replace into variants(variant_index, state, ref, alt, dosages, checksum) values (?, ?, ?, ?, ?, ?)",
        ((*row, _checksum(digest, *row)) for row in rows),
    )


def _unique_samples(ids: list[str]) -> bool:
    return len(set(ids)) == len(ids) and all(isinstance(value, str) and value.strip() not in {"", "."} for value in ids)


def valid_rows(connection: sqlite3.Connection, manifest: dict, limit: int) -> bool:
    """Validate every stored dosage before using or resuming a per-score panel."""
    requested = manifest.get("requested_variant_count")
    if not isinstance(requested, int) or not 0 <= requested <= limit:
        return False
    digest = manifest.get("variants_digest")
    samples = []
    for index, sample_id, checksum in connection.execute(
        "select sample_index, sample_id, checksum from samples order by sample_index"
    ):
        if checksum != _checksum(digest, index, sample_id):
            return False
        if index != len(samples):
            return False
        samples.append(sample_id)
    if not _unique_samples(samples):
        return False
    counts: Counter[str] = Counter()
    for index, state, ref, alt, blob, checksum in connection.execute(
        "select variant_index, state, ref, alt, dosages, checksum from variants"
    ):
        if checksum != _checksum(digest, index, state, ref, alt, blob):
            return False
        if not 0 <= index < requested:
            return False
        if state == STATE_FOUND:
            if not samples or not isinstance(blob, bytes) or len(blob) != len(samples):
                return False
            # Removing all diploid dosages must leave no missing codes or other bytes.
            if blob.translate(None, b"\x00\x01\x02"):
                return False
        elif state not in {STATE_NOT_IN_PANEL, STATE_OUTSIDE_PANEL_SCOPE} or blob is not None:
            return False
        counts[state] += 1
    if not manifest.get("complete"):
        return True
    return (
        counts.total() == requested and len(samples) == manifest.get("sample_count")
        and counts[STATE_FOUND] == manifest.get("found_variant_count")
        and counts[STATE_NOT_IN_PANEL] == manifest.get("not_in_panel_variant_count")
        and counts[STATE_OUTSIDE_PANEL_SCOPE] == manifest.get("outside_panel_scope_variant_count")
    )
