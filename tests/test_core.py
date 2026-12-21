from __future__ import annotations

import logging
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.collection_manager import _sort_title_matches
from app.config import LoggingConfig
from app.franchise_engine import calculate_recommendations
from app.logging_config import DailyFileHandler, RedactingFormatter, _remove_expired_logs, configure_logging
from app.ordering import OrderingError, order_movies
from app.viewing_store import ViewingStore


def movie(key: int, title: str, year: int = 2000, date: datetime | None = None):
    return SimpleNamespace(ratingKey=key, title=title, year=year, originallyAvailableAt=date)


class OrderingTests(unittest.TestCase):
    def test_release_date_and_title_ordering(self):
        items = [movie(2, "B", 2002), movie(1, "A", 2000), movie(3, "C", 2000)]
        self.assertEqual([m.ratingKey for m in order_movies(items, "release_date")], [1, 3, 2])
        self.assertEqual([m.ratingKey for m in order_movies(items, "title")], [1, 2, 3])

    def test_custom_ordering_and_validation(self):
        items = [movie(10, "First"), movie(20, "Second")]
        self.assertEqual([m.ratingKey for m in order_movies(items, "custom", ["id:20", "First"])], [20, 10])
        with self.assertRaises(OrderingError):
            order_movies(items, "custom", ["First"])


class FranchiseEngineTests(unittest.TestCase):
    def test_ranking_prefers_recent_activity_and_missing_dates_sort_last(self):
        older = datetime(2025, 1, 1, tzinfo=timezone.utc)
        newer = datetime(2026, 1, 1, tzinfo=timezone.utc)
        collections = [
            ("Alpha", [movie(1, "A1"), movie(2, "A2")], {"1": True, "2": False}, "release_date", None),
            ("Beta", [movie(3, "B1"), movie(4, "B2")], {"3": True, "4": False}, "release_date", None),
            ("Gamma", [movie(5, "G1"), movie(6, "G2")], {"5": True, "6": False}, "release_date", None),
        ]
        dates = {"1": older, "3": newer, "5": None}
        ranked = calculate_recommendations(collections, dates)
        self.assertEqual([(r.collection, r.movie.ratingKey) for r in ranked], [("Beta", 4), ("Alpha", 2), ("Gamma", 6)])


class SortTitleMatchingTests(unittest.TestCase):
    def test_default_title_tolerates_plex_stripped_leading_article(self):
        self.assertTrue(_sort_title_matches("Avengers", "The Avengers", explicit=False))
        self.assertTrue(_sort_title_matches("Incredible Hulk", "An Incredible Hulk", explicit=False))
        self.assertFalse(_sort_title_matches("Avengers", "The Avengers", explicit=True))
        self.assertTrue(_sort_title_matches("01 The Avengers", "01 The Avengers", explicit=True))


class ViewingStoreTests(unittest.TestCase):
    def test_save_read_delete_and_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "viewing.db"
            store = ViewingStore(str(db_path))
            now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
            store.save("s:1", 1, {"10": (True, now), "20": (False, None)}, replace=True)
            self.assertEqual(store.read("s:1", 1), {"10": (True, now), "20": (False, None)})
            store.delete("s:1", 1, {"20"})
            self.assertEqual(store.read("s:1", 1), {"10": (True, now)})
            store.save("s:1", 1, {"30": (True, None)}, replace=True)
            self.assertEqual(store.read("s:1", 1), {"30": (True, None)})

    def test_readonly_recovery_preserves_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "viewing.db"
            store = ViewingStore(str(db_path))
            store.save("s:1", 1, {"10": (True, None)}, replace=True)
            os.chmod(db_path, 0o444)
            try:
                # Re-run recovery helper directly so root test runners still exercise chmod.
                from app.viewing_store import _check_database_writable, _recover_readonly_database

                _recover_readonly_database(db_path)
                self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o644)
                _check_database_writable(db_path, False)
                os.chmod(db_path, 0o640)
                _recover_readonly_database(db_path)
                self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o640)
                with sqlite3.connect(db_path) as conn:
                    self.assertEqual(conn.execute("SELECT movie_key FROM viewing").fetchall(), [("10",)])
            finally:
                if db_path.exists():
                    os.chmod(db_path, 0o644)


class LoggingConfigTests(unittest.TestCase):
    def test_retention_keeps_expected_dates_and_closes_previous_handlers(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name in (
                "franchise-manager 2026-12-18.log",
                "franchise-manager 2026-12-19.log",
                "franchise-manager 2026-12-20.log",
                "franchise-manager 2026-12-21.log",
                "notes.txt",
            ):
                (directory / name).write_text("ok", encoding="utf-8")
            _remove_expired_logs(directory, 3, datetime(2026, 12, 21, tzinfo=timezone.utc))
            remaining = sorted(p.name for p in directory.iterdir())
            self.assertEqual(
                remaining,
                [
                    "franchise-manager 2026-12-19.log",
                    "franchise-manager 2026-12-20.log",
                    "franchise-manager 2026-12-21.log",
                    "notes.txt",
                ],
            )
            root = logging.getLogger()
            previous = list(root.handlers)
            try:
                configure_logging(LoggingConfig(level="INFO", directory=str(directory), retention_days=3))
                first_handlers = [h for h in root.handlers if isinstance(h, DailyFileHandler)]
                configure_logging(LoggingConfig(level="INFO", directory=str(directory), retention_days=3))
                self.assertTrue(all(h.stream is None for h in first_handlers))
            finally:
                for h in root.handlers[:]:
                    root.removeHandler(h)
                    h.close()
                for h in previous:
                    root.addHandler(h)

    def test_redacting_formatter_scrubs_secrets_always_and_identifiers_when_enabled(self):
        fmt = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
        secrets = ("my-plex-token-xyz", "my-webhook-secret-999")
        unredacted = RedactingFormatter(fmt, datefmt="%Y-%m-%d %H:%M:%S", redact_identifiers=False, secrets=secrets)
        redacted = RedactingFormatter(fmt, datefmt="%Y-%m-%d %H:%M:%S", redact_identifiers=True, secrets=secrets)

        def render(formatter: RedactingFormatter, logger_name: str, msg: str, *args) -> str:
            record = logging.LogRecord(logger_name, logging.INFO, __file__, 1, msg, args, None)
            return formatter.format(record)

        secret_line = render(
            unredacted,
            "app.refresh_service",
            "GET http://plex:32400/library/metadata/12345?X-Plex-Token=abc999&a=1 /webhook/plex/othersecret %s %s user_id=9554912",
            "my-plex-token-xyz",
            "my-webhook-secret-999",
        )
        self.assertNotIn("abc999", secret_line)
        self.assertNotIn("othersecret", secret_line)
        self.assertNotIn("my-plex-token-xyz", secret_line)
        self.assertNotIn("my-webhook-secret-999", secret_line)
        self.assertIn("user_id=9554912", secret_line)
        self.assertIn("/library/metadata/12345", secret_line)

        api_line = render(
            redacted,
            "app.api",
            "%s | Webhook received event=%s media_type=%s library_section_id=%s account_id=%s server_uuid=%s media_key=%s",
            "Debbie",
            "media.scrobble",
            "movie",
            "1",
            "9554912",
            "uuid-1234",
            "42",
        )
        self.assertNotIn("Debbie", api_line)
        self.assertNotIn("9554912", api_line)
        self.assertNotIn("uuid-1234", api_line)
        self.assertIn("| <redacted> | Webhook received", api_line)
        self.assertIn("library_section_id=<redacted>", api_line)
        self.assertIn("account_id=<redacted>", api_line)
        self.assertIn("server_uuid=<redacted>", api_line)
        self.assertIn("media_key=<redacted>", api_line)

        library_line = render(
            redacted,
            "app.api",
            "%s | Ignored webhook event=media.scrobble reason=wrong library section_id=%s expected=%s",
            "Debbie",
            "2",
            "1",
        )
        self.assertIn("section_id=<redacted> expected=<redacted>", library_line)

        acct_line = render(
            redacted,
            "app.refresh_service",
            "ACCOUNT REFRESH COMPLETE | name=%r | id=%s | unavailable_keys=%s | account=%r",
            "Debbie",
            9554912,
            ["10", "20"],
            "O'Brien",
        )
        self.assertNotIn("Debbie", acct_line)
        self.assertNotIn("9554912", acct_line)
        self.assertNotIn("O'Brien", acct_line)
        self.assertNotIn("10", acct_line)
        self.assertIn("name=<redacted>", acct_line)
        self.assertIn("id=<redacted>", acct_line)
        self.assertIn("unavailable_keys=<redacted>", acct_line)
        self.assertIn("account=<redacted>", acct_line)

        self.assertIn(
            "user_id=all",
            render(redacted, "app.refresh_service", "Refresh queued reason=startup user_id=all"),
        )
        self.assertIn(
            "for account <redacted>",
            render(redacted, "app.refresh_service", "Unable to read viewing history for account 9554912: boom"),
        )
        self.assertIn(
            "Plex account ID <redacted>",
            render(redacted, "app.refresh_service", "Plex account ID 9554912 is absent"),
        )
        self.assertIn(
            "/library/metadata/<redacted>",
            render(redacted, "app.refresh_service", "GET http://plex:32400/library/metadata/12345"),
        )


if __name__ == "__main__":
    unittest.main()
