from __future__ import annotations

import sqlite3
import logging
import os
import shutil
import stat
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


def _sidecars(path: Path) -> list[Path]:
    return [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
            if Path(str(path) + suffix).exists()]


def _recover_readonly_database(path: Path) -> None:
    """Replace a read-only file with a writable SQLite snapshot, retaining a backup."""
    if _sidecars(path):
        raise RuntimeError("Database has SQLite sidecar files; stop other database users before recovery")
    before = path.stat()
    fd, backup_name = tempfile.mkstemp(prefix=path.name + ".readonly-backup-", suffix=".db", dir=path.parent)
    os.close(fd)
    backup = Path(backup_name)
    replacement = None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(backup)) as destination:
                source.backup(destination)
        fd, replacement_name = tempfile.mkstemp(prefix=path.name + ".replacement-", dir=path.parent)
        os.close(fd)
        replacement = Path(replacement_name)
        shutil.copyfile(backup, replacement)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns) or _sidecars(path):
            raise RuntimeError("Database changed during recovery; original left in place")
        os.chmod(replacement, stat.S_IMODE(before.st_mode) | stat.S_IWUSR)
        os.replace(replacement, path)
        logger.warning("Recovered writable database=%s | backup=%s", path, backup)
    finally:
        if replacement is not None:
            replacement.unlink(missing_ok=True)


def _check_database_writable(path: Path, recover: bool) -> None:
    if not path.exists():
        return
    try:
        with closing(sqlite3.connect(path, timeout=30)) as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            db.execute(f"PRAGMA user_version = {version}")
            db.rollback()
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 0xff != sqlite3.SQLITE_READONLY:
            raise
        if not recover:
            raise RuntimeError(
                f"Database {path} is read-only. Ensure the app can write the database and its directory, "
                "or enable cache.recover_readonly_database for a backed-up replacement."
            ) from exc
        _recover_readonly_database(path)
        _check_database_writable(path, False)


class ViewingStore:
    """Persist account viewing state for movies in the shared collection cache."""

    def __init__(self, path: str, recover_readonly_database: bool = False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _check_database_writable(self.path, recover_readonly_database)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS viewing (
                scope TEXT NOT NULL, user_id INTEGER NOT NULL, movie_key TEXT NOT NULL,
                watched INTEGER NOT NULL, viewed_at TEXT,
                PRIMARY KEY (scope, user_id, movie_key))""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def read(self, scope: str, user_id: int) -> dict[str, tuple[bool, datetime | None]]:
        with self._connect() as db:
            rows = db.execute("SELECT movie_key, watched, viewed_at FROM viewing WHERE scope=? AND user_id=?", (scope, user_id)).fetchall()
        return {key: (bool(watched), datetime.fromisoformat(date) if date else None) for key, watched, date in rows}

    def delete(self, scope: str, user_id: int, keys: set[str]) -> None:
        if not keys:
            return
        with self._connect() as db:
            db.executemany("DELETE FROM viewing WHERE scope=? AND user_id=? AND movie_key=?",
                           ((scope, user_id, key) for key in keys))

    def save(self, scope: str, user_id: int, states: dict[str, tuple[bool, datetime | None]], replace: bool) -> None:
        rows = []
        for key, (watched, date) in states.items():
            if date is not None and date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            rows.append((scope, user_id, key, int(watched), date.isoformat() if date else None))
        with self._connect() as db:
            if replace:
                db.execute("DELETE FROM viewing WHERE scope=? AND user_id=?", (scope, user_id))
            db.executemany("INSERT OR REPLACE INTO viewing VALUES (?, ?, ?, ?, ?)", rows)
