from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..runtime.external import utc_now
from ..runtime.paths import genomi_data_root
from ..runtime.sqlite_support import LONG_WRITE_BUSY_TIMEOUT_SECONDS, connect_sqlite
from . import hybrid
from ._snapshot import IndexSnapshot, empty_search, json_loads

JsonObject = dict[str, Any]
PUBLIC_INDEX_DIR = ("indexes", "public")
PRIVATE_INDEX_DIR = ("indexes", "private")


def public_index_path(source: str, root: str | Path | None = None) -> Path:
    return genomi_data_root(root).joinpath(*PUBLIC_INDEX_DIR) / f"{_safe_source_name(source)}.sqlite"


def private_index_path(evidence_dir: str | Path, source: str) -> Path:
    return Path(evidence_dir).expanduser() / "indexes" / f"{_safe_source_name(source)}.sqlite"


def refresh_index(
    path: str | Path,
    *,
    source: str,
    documents: Iterable[hybrid.RetrievalDocument],
    field_weights: Mapping[str, float],
    scope: str,
    provenance: Mapping[str, Any] | None = None,
) -> JsonObject:
    docs = list(documents)
    fields = hybrid.field_order((doc.fields for doc in docs), field_weights)
    db_path = Path(path).expanduser()
    generated_at = utc_now()
    metadata = {
        "source": source,
        "scope": scope,
        "field_weights": {str(key): float(value) for key, value in field_weights.items()},
        "fields": fields,
        "document_count": len(docs),
        "generated_at": generated_at,
        "provenance": dict(provenance or {}),
    }
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        _write_index(db_path, docs, metadata)
    else:
        with tempfile.TemporaryDirectory(dir=db_path.parent) as staging:
            pending = Path(staging) / "index"
            _write_index(pending, docs, metadata)
            try:
                os.link(pending, db_path)
            except FileExistsError:
                # A concurrent creator published first. Join its WAL instead of replacing the file.
                _write_index(db_path, docs, metadata)
    return {
        "status": "completed",
        "index_path": str(db_path),
        "source": source,
        "scope": scope,
        "document_count": len(docs),
        "field_count": len(fields),
        "generated_at": generated_at,
        "provenance": metadata["provenance"],
    }


def _write_index(
    db_path: Path, docs: list[hybrid.RetrievalDocument], metadata: JsonObject,
) -> None:
    fields = metadata["fields"]
    with connect_sqlite(
        db_path,
        timeout_seconds=LONG_WRITE_BUSY_TIMEOUT_SECONDS,
        wal=True,
        foreign_keys=False,
    ) as connection:
        columns = ", ".join(_quote_identifier(field) for field in fields)
        _reset_schema(connection, columns)
        encode = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode
        metadata_json = {key: encode(value) for key, value in metadata.items()}
        connection.executemany(
            "insert into retrieval_metadata(key, value_json) values (?, ?)",
            metadata_json.items(),
        )
        provenance_json = metadata_json["provenance"]
        connection.executemany(
            """
            insert into retrieval_documents(
              rowid, doc_id, payload_json, fields_json, facets_json, provenance_json
            )
            values (?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    rowid,
                    doc.doc_id,
                    encode(doc.payload),
                    encode(dict(doc.fields)),
                    encode(dict(doc.facets)) if doc.facets else "{}",
                    provenance_json,
                )
                for rowid, doc in enumerate(docs, start=1)
            ),
        )
        if fields:
            placeholders = ", ".join("?" for _ in fields)
            connection.executemany(
                f"insert into retrieval_fts(rowid, {columns}) values (?, {placeholders})",
                (
                    [rowid, *[str(doc.fields.get(field) or "") for field in fields]]
                    for rowid, doc in enumerate(docs, start=1)
                ),
            )


def search_index(
    path: str | Path,
    *,
    queries: Iterable[hybrid.RetrievalQuery],
    field_weights: Mapping[str, float] | None = None,
    required_facets: Mapping[str, Sequence[str]] | None = None,
    limit: int = 20,
) -> JsonObject:
    db_path = Path(path).expanduser()
    if not db_path.exists():
        return empty_search(db_path)
    with open_index(db_path) as snapshot:
        return snapshot.search(
            queries=queries, field_weights=field_weights, required_facets=required_facets, limit=limit,
        )


@contextmanager
def open_index(path: str | Path) -> Iterator[IndexSnapshot]:
    db_path = Path(path).expanduser()
    with connect_sqlite(db_path, row_factory=False) as connection:
        connection.execute("begin")
        _ensure_read_schema(connection)
        yield IndexSnapshot(connection, db_path)


def load_documents(path: str | Path) -> list[hybrid.RetrievalDocument]:
    db_path = Path(path).expanduser()
    if not db_path.exists():
        return []
    with connect_sqlite(db_path) as connection:
        _ensure_read_schema(connection)
        return _read_documents(connection)


def _read_documents(connection: sqlite3.Connection) -> list[hybrid.RetrievalDocument]:
    rows = connection.execute(
        "select doc_id, payload_json, fields_json, facets_json from retrieval_documents order by rowid"
    )
    return [
        hybrid.RetrievalDocument(
            doc_id=str(doc_id),
            fields=json_loads(fields, {}),
            payload=json_loads(payload, {}),
            facets=json_loads(facets, {}),
        )
        for doc_id, payload, fields, facets in rows
    ]


def read_metadata(path: str | Path) -> JsonObject:
    db_path = Path(path).expanduser()
    if not db_path.exists():
        return {}
    with open_index(db_path) as snapshot:
        return snapshot.metadata


def list_index_files(root: str | Path | None = None) -> list[JsonObject]:
    base = genomi_data_root(root).joinpath(*PUBLIC_INDEX_DIR)
    records: list[JsonObject] = []
    if base.exists():
        for path in sorted(base.glob("*.sqlite")):
            metadata = read_metadata(path)
            records.append(_index_record(path, metadata, default_scope="public"))
    return records


def describe_index(path: str | Path, *, default_scope: str = "public") -> JsonObject:
    db_path = Path(path).expanduser()
    return _index_record(db_path, read_metadata(db_path), default_scope=default_scope)


def _reset_schema(connection: sqlite3.Connection, columns: str) -> None:
    connection.executescript(
        """
        begin immediate;
        drop table if exists retrieval_metadata;
        drop table if exists retrieval_documents;
        drop table if exists retrieval_fts;

        create table retrieval_metadata (
          key text primary key,
          value_json text not null
        );

        create table retrieval_documents (
          rowid integer primary key,
          doc_id text not null unique,
          payload_json text not null,
          fields_json text not null,
          facets_json text not null,
          provenance_json text not null
        );
        """
    )
    connection.execute(
        f"create virtual table retrieval_fts using fts5({columns or 'content'}, tokenize='unicode61 remove_diacritics 2')"
    )


def _ensure_read_schema(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "select name from sqlite_master where type = 'table' and name = 'retrieval_documents'"
    ).fetchone()
    if row is None:
        raise sqlite3.OperationalError("not a Genomi retrieval index")


def _index_record(path: Path, metadata: JsonObject, *, default_scope: str) -> JsonObject:
    return {
        "index_path": str(path),
        "exists": path.exists(),
        "source": metadata.get("source") or path.stem,
        "scope": metadata.get("scope") or default_scope,
        "document_count": metadata.get("document_count", 0),
        "generated_at": metadata.get("generated_at"),
        "provenance": metadata.get("provenance") or {},
    }


def _safe_source_name(source: str) -> str:
    safe = "".join(character.lower() if character.isalnum() else "_" for character in str(source or "").strip())
    safe = "_".join(part for part in safe.split("_") if part)
    return safe or "index"


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'
