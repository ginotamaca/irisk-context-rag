"""The manifest: which documents each collection holds, and in which version (D7).

A SQLite database in the state folder. Ingest reads it to skip unchanged documents without asking
Qdrant. It records each document's source, content hash, pipeline fingerprint, tags and status, and
a history of runs. It never holds document text.

A document is "pending" from just before its new chunks are stored until its old ones are deleted,
and "complete" after that. A run that stops in between leaves it pending, and the next ingest
indexes it again, whatever its content is by then.
"""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path

MANIFEST_FILE = "manifest.db"
SCHEMA_VERSION = 1
PENDING = "pending"
COMPLETE = "complete"
_BUSY_TIMEOUT_SECONDS = 30

_SCHEMA = """
CREATE TABLE documents (
    collection TEXT NOT NULL,
    document_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_key TEXT NOT NULL,
    locator TEXT NOT NULL,
    display_path TEXT NOT NULL,
    file_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    modified_at TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    extra_tags TEXT NOT NULL,
    tags TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'complete')),
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT,
    PRIMARY KEY (collection, document_id)
);
CREATE INDEX documents_by_project ON documents (project_id, collection);
CREATE TABLE runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT,
    indexed INTEGER NOT NULL DEFAULT 0,
    unchanged INTEGER NOT NULL DEFAULT 0,
    details_updated INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0
);
"""


class ManifestError(Exception):
    """The manifest can't be opened or read."""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class DocumentRecord:
    collection: str
    document_id: str
    project_id: str
    source_type: str
    source_key: str
    locator: str
    display_path: str
    file_type: str
    size_bytes: int
    modified_at: str
    content_sha256: str
    fingerprint: str
    extra_tags: tuple[str, ...]  # Given with --tag. The project's own tags come from the config.
    tags: tuple[str, ...]  # Every tag on the document's chunks.
    status: str
    chunk_count: int
    indexed_at: str | None

    @property
    def complete(self) -> bool:
        return self.status == COMPLETE


@dataclass(frozen=True)
class RunCounts:
    indexed: int = 0
    unchanged: int = 0
    details_updated: int = 0  # Same content: only the path, date or tags changed.
    failed: int = 0
    missing: int = 0
    removed: int = 0


@dataclass(frozen=True)
class RunRecord:
    project_id: str
    command: str
    started_at: str
    finished_at: str | None
    outcome: str | None  # None if the run stopped without recording how it ended.
    counts: RunCounts


_DOCUMENT_COLUMNS = (
    "collection, document_id, project_id, source_type, source_key, locator, display_path, "
    "file_type, size_bytes, modified_at, content_sha256, fingerprint, extra_tags, tags, status, "
    "chunk_count, indexed_at"
)


def _record(row: sqlite3.Row) -> DocumentRecord:
    data = dict(row)
    data["extra_tags"] = tuple(json.loads(data["extra_tags"]))
    data["tags"] = tuple(json.loads(data["tags"]))
    return DocumentRecord(**data)


def manifest_path(state_dir: Path) -> Path:
    return state_dir / MANIFEST_FILE


class Manifest:
    """Use open_manifest() to write, or open_manifest_read_only() to only read."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._db = connection
        self._db.row_factory = sqlite3.Row
        self._path = path

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self._db
        except sqlite3.DatabaseError as exc:
            raise ManifestError(f"The manifest at {self._path} can't be read ({exc})") from None

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Apply every change in the block, or none of them."""
        try:
            with self._db:
                yield self._db
        except sqlite3.DatabaseError as exc:
            raise ManifestError(f"The manifest at {self._path} can't be updated ({exc})") from None

    def get(self, collection: str, document_id: str) -> DocumentRecord | None:
        with self._reading() as db:
            row = db.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents "
                "WHERE collection = ? AND document_id = ?",
                (collection, document_id),
            ).fetchone()
        return None if row is None else _record(row)

    def documents(self, collection: str, project_id: str) -> list[DocumentRecord]:
        with self._reading() as db:
            rows = db.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents "
                "WHERE collection = ? AND project_id = ? ORDER BY source_key",
                (collection, project_id),
            ).fetchall()
        return [_record(row) for row in rows]

    def find(self, project_id: str, id_prefix: str) -> list[DocumentRecord]:
        """Return a project's records whose document ID starts with id_prefix, in any collection."""
        with self._reading() as db:
            rows = db.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents "
                "WHERE project_id = ? AND substr(document_id, 1, ?) = ? "
                "ORDER BY document_id, collection",
                (project_id, len(id_prefix), id_prefix),
            ).fetchall()
        return [_record(row) for row in rows]

    def document_counts(self, collection: str) -> dict[str, tuple[int, int]]:
        """Return each project's complete and pending document counts in one collection."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT project_id, SUM(status = 'complete'), SUM(status = 'pending') "
                "FROM documents WHERE collection = ? GROUP BY project_id ORDER BY project_id",
                (collection,),
            ).fetchall()
        return {row[0]: (row[1], row[2]) for row in rows}

    def mark_pending(self, record: DocumentRecord) -> None:
        """Record a document's new version before its chunks are stored."""
        values = {
            **asdict(record),
            "extra_tags": json.dumps(list(record.extra_tags)),
            "tags": json.dumps(list(record.tags)),
            "status": PENDING,
        }
        columns = _DOCUMENT_COLUMNS.split(", ")
        with self._transaction() as db:
            db.execute(
                f"INSERT OR REPLACE INTO documents ({_DOCUMENT_COLUMNS}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                [values[column] for column in columns],
            )

    def mark_complete(self, collection: str, document_id: str, indexed_at: str) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE documents SET status = ?, indexed_at = ? "
                "WHERE collection = ? AND document_id = ?",
                (COMPLETE, indexed_at, collection, document_id),
            )

    def update_details(
        self,
        collection: str,
        document_id: str,
        *,
        locator: str,
        display_path: str,
        modified_at: str,
        extra_tags: tuple[str, ...],
        tags: tuple[str, ...],
    ) -> None:
        """Record details that changed while the content stayed the same."""
        with self._transaction() as db:
            db.execute(
                "UPDATE documents SET locator = ?, display_path = ?, modified_at = ?, "
                "extra_tags = ?, tags = ? WHERE collection = ? AND document_id = ?",
                (
                    locator,
                    display_path,
                    modified_at,
                    json.dumps(list(extra_tags)),
                    json.dumps(list(tags)),
                    collection,
                    document_id,
                ),
            )

    def remove(self, project_id: str, document_id: str) -> int:
        """Forget a document in every collection, and return how many records were removed."""
        with self._transaction() as db:
            cursor = db.execute(
                "DELETE FROM documents WHERE project_id = ? AND document_id = ?",
                (project_id, document_id),
            )
        return cursor.rowcount

    def start_run(self, project_id: str, command: str) -> int:
        with self._transaction() as db:
            cursor = db.execute(
                "INSERT INTO runs (project_id, command, started_at) VALUES (?, ?, ?)",
                (project_id, command, utc_now()),
            )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def finish_run(self, run_id: int, outcome: str, counts: RunCounts) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE runs SET finished_at = ?, outcome = ?, indexed = ?, unchanged = ?, "
                "details_updated = ?, failed = ?, missing = ?, removed = ? WHERE run_id = ?",
                (
                    utc_now(),
                    outcome,
                    counts.indexed,
                    counts.unchanged,
                    counts.details_updated,
                    counts.failed,
                    counts.missing,
                    counts.removed,
                    run_id,
                ),
            )

    def last_run(self) -> RunRecord | None:
        with self._reading() as db:
            row = db.execute(
                "SELECT project_id, command, started_at, finished_at, outcome, indexed, "
                "unchanged, details_updated, failed, missing, removed FROM runs "
                "ORDER BY run_id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        counts = RunCounts(**{field.name: row[field.name] for field in fields(RunCounts)})
        return RunRecord(
            row["project_id"],
            row["command"],
            row["started_at"],
            row["finished_at"],
            row["outcome"],
            counts,
        )

    def close(self) -> None:
        self._db.close()


def _check_schema(connection: sqlite3.Connection, path: Path, writable: bool) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version == 0 and writable:
        # One transaction, so a crash can't leave half the tables.
        connection.executescript(
            f"BEGIN; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
        )
        return
    if version == 0:
        raise ManifestError(f"The manifest at {path} hasn't been set up yet")
    raise ManifestError(
        f"The manifest at {path} has format {version}, and this version of the tool reads "
        f"format {SCHEMA_VERSION}"
    )


def _create_owner_only(path: Path) -> None:
    """Create the file readable only by its owner, before SQLite opens it."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    os.close(descriptor)


def open_manifest(state_dir: Path) -> Manifest:
    """Open the manifest to read and write, creating it if needed."""
    path = manifest_path(state_dir)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _create_owner_only(path)
    try:
        connection = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_SECONDS)
        try:
            _check_schema(connection, path, writable=True)
        except BaseException:
            connection.close()
            raise
    except sqlite3.DatabaseError as exc:
        raise ManifestError(f"The manifest at {path} can't be opened ({exc})") from None
    return Manifest(connection, path)


def open_manifest_read_only(state_dir: Path) -> Manifest | None:
    """Open the manifest only to read. Returns None if it doesn't exist, and never creates it."""
    path = manifest_path(state_dir)
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(
            f"{path.as_uri()}?mode=ro", uri=True, timeout=_BUSY_TIMEOUT_SECONDS
        )
        try:
            _check_schema(connection, path, writable=False)
        except BaseException:
            connection.close()
            raise
    except sqlite3.DatabaseError as exc:
        raise ManifestError(f"The manifest at {path} can't be opened ({exc})") from None
    return Manifest(connection, path)
