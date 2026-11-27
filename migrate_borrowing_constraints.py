"""Add single-copy borrowing protection without changing existing data.

Run explicitly with python -B migrate_borrowing_constraints.py. Service startup
never migrates a database. Backups are retained under the workspace .backups/.
"""

import argparse
import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4


BASE_DIR = Path(__file__).resolve().parent
WORKSPACE = BASE_DIR.parent
DATABASE = BASE_DIR / "library.db"
INDEX_NAME = "ux_borrow_records_active_book"
INDEX_SQL = (
    f"CREATE UNIQUE INDEX {INDEX_NAME} "
    "ON borrow_records(book_id) WHERE is_returned = 0"
)
BORROW_COLUMNS = (
    "record_id", "user_id", "book_id", "isbn", "is_returned",
    "borrow_time", "return_time", "due_date",
)


class ExistingBorrowingConflict(ValueError):
    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__(
            "Multiple active borrowings found; no records were changed: "
            + json.dumps(conflicts, ensure_ascii=False)
        )


def active_index_is_current(connection):
    """Inspect uniqueness, indexed column/collation, and the active predicate."""
    obj = connection.execute(
        "SELECT type, tbl_name, sql FROM sqlite_master WHERE name = ?", (INDEX_NAME,),
    ).fetchone()
    if obj is None or obj[0] != "index" or obj[1] != "borrow_records" or not obj[2]:
        return False
    index = next((row for row in connection.execute("PRAGMA index_list(borrow_records)")
                  if row[1] == INDEX_NAME), None)
    if index is None or index[2] != 1 or index[4] != 1:
        return False
    keys = [row for row in connection.execute(f"PRAGMA index_xinfo({INDEX_NAME})") if row[5]]
    if len(keys) != 1 or keys[0][2] != "book_id" or keys[0][3] != 0 or keys[0][4] != "BINARY":
        return False
    match = re.search(r"\bWHERE\s+(.+?)\s*;?\s*$", obj[2], re.IGNORECASE | re.DOTALL)
    if match is None:
        return False
    predicate = match[1].strip().strip("() ")
    return re.fullmatch(
        r'(?:is_returned|"is_returned"|`is_returned`|\[is_returned\])\s*=\s*0',
        predicate, re.IGNORECASE,
    ) is not None


def data_fingerprint(connection):
    """Hash all table rows and autoincrement values, excluding schema changes."""
    digest = hashlib.sha256()
    for statement in connection.iterdump():
        if statement.startswith(("INSERT INTO ", 'DELETE FROM "sqlite_sequence"')):
            digest.update(statement.encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def validate_database(connection):
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed; migration stopped")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Existing foreign-key violations; migration stopped")
    columns = connection.execute("PRAGMA table_info(borrow_records)").fetchall()
    if tuple(row[1] for row in columns) != BORROW_COLUMNS:
        raise ValueError("Unexpected borrow_records columns; migration stopped")
    if any(not row[3] for row in columns if row[1] in ("book_id", "is_returned")):
        raise ValueError("book_id and is_returned must be NOT NULL")
    if connection.execute(
        "SELECT 1 FROM borrow_records WHERE is_returned NOT IN (0,1) LIMIT 1"
    ).fetchone():
        raise ValueError("Invalid existing borrowing status; migration stopped")
    duplicates = connection.execute(
        "SELECT book_id FROM borrow_records WHERE is_returned = 0 "
        "GROUP BY book_id HAVING COUNT(*) > 1 ORDER BY book_id"
    ).fetchall()
    if duplicates:
        conflicts = [{"book_id": book_id, "record_ids": [row[0] for row in connection.execute(
            "SELECT record_id FROM borrow_records WHERE book_id = ? AND is_returned = 0 "
            "ORDER BY record_id", (book_id,),
        )]} for (book_id,) in duplicates]
        raise ExistingBorrowingConflict(conflicts)


def default_backup_directory(database):
    try:
        relative_parent = database.parent.relative_to(WORKSPACE)
    except ValueError:
        return database.parent / ".backups"
    return WORKSPACE / ".backups" / relative_parent


def backup_database(database, directory, timeout):
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d-%H%M%S-%f")
    backup = directory / f"{database.stem}.{stamp}-{uuid4().hex[:8]}{database.suffix}"
    with backup.open("xb"):
        pass
    deadline = time.monotonic() + timeout

    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError("Database backup exceeded its time limit")

    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=timeout)) as source:
            with closing(sqlite3.connect(backup, timeout=timeout)) as destination:
                source.backup(destination, pages=256, progress=progress, sleep=0.05)
                if destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Backup integrity check failed")
                if destination.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("Backup foreign-key check failed")
    except Exception as exc:
        raise RuntimeError(f"Backup failed; migration stopped. Backup file retained: {backup}") from exc
    return backup


def migrate_borrowing_constraints(database=DATABASE, backup_directory=None, timeout=5.0):
    database = Path(database).resolve()
    if not database.is_file():
        raise FileNotFoundError(f"Database not found: {database}")
    if not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise ValueError("timeout must be greater than 0 and at most 60 seconds")
    directory = Path(backup_directory).resolve() if backup_directory else default_backup_directory(database)
    backup = None
    with closing(sqlite3.connect(
        database.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=timeout,
    )) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        # Reserve the only writer before preflight and the separate read backup.
        # This keeps the backup and migration input at the same committed state.
        connection.execute("BEGIN IMMEDIATE")
        try:
            validate_database(connection)
            if active_index_is_current(connection):
                connection.rollback()
                return {"changed": False, "index": INDEX_NAME, "backup": None}
            if connection.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (INDEX_NAME,)).fetchone():
                raise ValueError("An object named " + INDEX_NAME + " has a different definition; stopped")
            before = data_fingerprint(connection)
            objects = connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall()
            backup = backup_database(database, directory, timeout)
            with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as saved:
                if data_fingerprint(saved) != before:
                    raise ValueError("Backup data differs from migration input")
            connection.execute(INDEX_SQL)
            validate_database(connection)
            if not active_index_is_current(connection) or data_fingerprint(connection) != before:
                raise ValueError("Post-migration verification failed")
            remaining_objects = connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name != ? ORDER BY type, name",
                (INDEX_NAME,),
            ).fetchall()
            if remaining_objects != objects:
                raise ValueError("Unexpected schema change; rolling back")
            connection.commit()
        except Exception as exc:
            connection.rollback()
            if backup is not None:
                raise RuntimeError(f"Migration rolled back: {exc}. Original database backup: {backup}") from exc
            raise
    return {"changed": True, "index": INDEX_NAME, "backup": str(backup), "data_sha256": before}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATABASE)
    parser.add_argument("--backup-directory", type=Path)
    parser.add_argument("--timeout", type=float, default=5.0)
    args = parser.parse_args()
    try:
        result = migrate_borrowing_constraints(args.database, args.backup_directory, args.timeout)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Migration failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
