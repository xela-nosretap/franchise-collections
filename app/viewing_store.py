from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class ViewingStore:
    """Persist account viewing state for movies in the shared collection cache."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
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
