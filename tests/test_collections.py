from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.collection_manager import IncompleteCollectionError, synchronize
from app.collection_scanner import ScanError, scan_collections
from tests.test_service import _make_config


def movie(key: int):
    return SimpleNamespace(ratingKey=key, title=f"Movie {key}", year=2000 + key, type="movie")


class FakeCollection:
    def __init__(self, title, movies, labels=(), child_count=None):
        self.ratingKey = title
        self.title = self.titleSort = title
        self.members = list(movies)
        self.labels = [SimpleNamespace(tag=label) for label in labels]
        self.childCount = len(self.members) if child_count is None else child_count
        self.smart = False
        self.collectionSort = 0

    def items(self):
        return list(self.members)

    def addItems(self, items):
        self.members.extend(items)

    def removeItems(self, items):
        self.members = [m for m in self.members if m not in items]

    def sortUpdate(self, sort):
        self.collectionSort = 2

    def moveItem(self, item, after=None):
        self.members.remove(item)
        self.members.insert(self.members.index(after) + 1 if after else 0, item)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = _make_config(str(Path(tmp.name) / "db.sqlite"))

    def test_scan_skips_output_ignored_and_small_collections(self):
        pair = [movie(1), movie(2)]
        section = SimpleNamespace(collections=lambda: [
            FakeCollection("Franchise", pair[::-1]),
            FakeCollection("continue watching", pair),
            FakeCollection("Umbrella", pair, labels=[" IgnoreFranchises "]),
            FakeCollection("Single", pair[:1]),
        ])
        scanned = scan_collections(section, self.config)
        self.assertEqual([entry[0] for entry in scanned], ["Franchise"])
        self.assertEqual([m.ratingKey for m in scanned[0][1]], [1, 2])

    def test_scan_rejects_incomplete_member_list(self):
        section = SimpleNamespace(collections=lambda: [FakeCollection("Franchise", [movie(1)], child_count=2)])
        with self.assertRaises(ScanError):
            scan_collections(section, self.config)

    def _sync(self, dry_run, protected=None):
        a1, a2, b1, b2, old = (movie(k) for k in (1, 2, 3, 4, 9))
        output = FakeCollection("Continue Watching", [old, a2])
        settings = replace(self.config.settings, output_collection="Continue Watching", dry_run=dry_run)
        scanned = [("A", [a1, a2], {"1": True, "2": False}, "release_date", None),
                   ("B", [b1, b2], {"3": True, "4": False}, "release_date", None)]
        dates = {"1": datetime(2026, 1, 1, tzinfo=timezone.utc), "3": datetime(2026, 2, 1, tzinfo=timezone.utc)}
        section = SimpleNamespace(collections=lambda: [output])
        try:
            synchronize(section, scanned, replace(self.config, settings=settings), dates, protected=protected)
        finally:
            self.keys = [m.ratingKey for m in output.members]

    def test_sync_puts_most_recent_franchise_first(self):
        self._sync(dry_run=False)
        self.assertEqual(self.keys, [4, 2])

    def test_dry_run_and_protected_movies_leave_output_unchanged(self):
        self._sync(dry_run=True)
        self.assertEqual(self.keys, [9, 2])
        with self.assertRaises(IncompleteCollectionError):
            self._sync(dry_run=False, protected={"9"})
        self.assertEqual(self.keys, [9, 2])


if __name__ == "__main__":
    unittest.main()
