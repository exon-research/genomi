"""Finding snapshots of one genome, kept beside its Active Genome Index.

Each genome has its own store in its work directory, so a snapshot is reached
only through the genome it was read from and is removed with that genome.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from ...runtime.external import utc_now
from ...runtime.private_storage import PRIVATE_FILE_MODE
from ...runtime.sqlite_support import connect_sqlite

JsonObject = dict[str, Any]

STORE_NAME = "finding-snapshots.sqlite"
_SNAPSHOT_FIELDS = (
    "finding_snapshot_id",
    "source",
    "library",
    "library_version",
    "library_retrieved_at",
    "agi_snapshot_id",
    "recorded_at",
    "finding_count",
)


def store_path(agi_work_dir: str | Path) -> Path:
    return Path(agi_work_dir) / STORE_NAME


def record_snapshot(
    store: Path,
    *,
    source: str,
    library: str,
    library_version: str,
    library_retrieved_at: str | None,
    agi_snapshot_id: str | None,
    findings: dict[str, JsonObject],
) -> JsonObject:
    """Store one reading of ``source`` and return its snapshot record."""

    snapshot = {
        "finding_snapshot_id": f"finding-snapshot-{uuid.uuid4().hex[:12]}",
        "source": source,
        "library": library,
        "library_version": library_version,
        "library_retrieved_at": library_retrieved_at,
        "agi_snapshot_id": agi_snapshot_id,
        "recorded_at": utc_now(),
        "finding_count": len(findings),
    }
    with _connect(store) as connection:
        connection.execute(
            f"insert into finding_snapshots({', '.join(_SNAPSHOT_FIELDS)}) "
            f"values ({', '.join('?' for _field in _SNAPSHOT_FIELDS)})",
            [snapshot[field] for field in _SNAPSHOT_FIELDS],
        )
        connection.executemany(
            "insert into snapshot_findings(finding_snapshot_id, finding_key, finding_json) values (?, ?, ?)",
            (
                (snapshot["finding_snapshot_id"], key, json.dumps(finding, sort_keys=True))
                for key, finding in findings.items()
            ),
        )
        connection.commit()
    return snapshot


def list_snapshots(store: Path, source: str) -> list[JsonObject]:
    """Snapshots of ``source`` for this genome, most recent first."""

    if not store.exists():
        return []
    with _connect(store) as connection:
        rows = connection.execute(
            f"select {', '.join(_SNAPSHOT_FIELDS)} from finding_snapshots "
            "where source = ? order by recorded_at desc, rowid desc",
            (source,),
        ).fetchall()
    return [dict(row) for row in rows]


def snapshot_findings(store: Path, finding_snapshot_id: str) -> dict[str, JsonObject]:
    with _connect(store) as connection:
        rows = connection.execute(
            "select finding_key, finding_json from snapshot_findings where finding_snapshot_id = ?",
            (finding_snapshot_id,),
        ).fetchall()
    return {row["finding_key"]: json.loads(row["finding_json"]) for row in rows}


def _connect(store: Path) -> sqlite3.Connection:
    connection = connect_sqlite(store, create_parent=True, foreign_keys=True)
    connection.executescript(
        """
        create table if not exists finding_snapshots (
          finding_snapshot_id text primary key,
          source text not null,
          library text not null,
          library_version text not null,
          library_retrieved_at text,
          agi_snapshot_id text,
          recorded_at text not null,
          finding_count integer not null
        );

        create table if not exists snapshot_findings (
          finding_snapshot_id text not null references finding_snapshots(finding_snapshot_id) on delete cascade,
          finding_key text not null,
          finding_json text not null,
          primary key (finding_snapshot_id, finding_key)
        ) without rowid;
        """
    )
    os.chmod(store, PRIVATE_FILE_MODE)
    return connection
