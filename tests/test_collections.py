from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.collection_manager import IncompleteCollectionError, SyncSafetyError, synchronize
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


class CreateAndPublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = _make_config(str(Path(tmp.name) / "db.sqlite"))
        self.collections = []
        self.created_with = []
        self.promotions = 0
        self.hub = SimpleNamespace(promotedToOwnHome=False, promoteHome=self._promote)
        self.section = SimpleNamespace(
            collections=lambda: list(self.collections),
            createCollection=self._create,
            search=lambda maxresults: [movie(99)],
        )

    def _promote(self):
        self.promotions += 1
        self.hub.promotedToOwnHome = True

    def _create(self, title, items):
        self.created_with.append([m.ratingKey for m in items])
        collection = FakeCollection(title, items)
        collection.visibility = lambda: self.hub
        self.collections.append(collection)
        return collection

    def _sync(self, watched, dry_run=False, publish_home=False, publish_section=None):
        settings = replace(self.config.settings, output_collection="Continue Watching",
                           dry_run=dry_run, publish_home=publish_home)
        scanned = [("A", [movie(1), movie(2)], {"1": watched, "2": False}, "release_date", None)]
        return synchronize(self.section, scanned, replace(self.config, settings=settings), {},
                           publish_section=publish_section)

    def test_missing_output_is_created_with_recommendations(self):
        report = self._sync(watched=True)
        self.assertTrue(report.created)
        self.assertEqual([m.ratingKey for m in self.collections[0].members], [2])

    def test_empty_output_is_created_without_keeping_the_seed_movie(self):
        report = self._sync(watched=False)
        self.assertTrue(report.created)
        self.assertEqual(self.created_with, [[99]])
        self.assertEqual(self.collections[0].members, [])

    def test_dry_run_neither_creates_nor_publishes(self):
        self._sync(watched=True, dry_run=True, publish_home=True)
        self.assertEqual((self.collections, self.promotions), ([], 0))

    def test_home_is_promoted_once(self):
        for _ in range(2):
            self.assertTrue(self._sync(watched=True, publish_home=True, publish_section=self.section).published_home)
        self.assertEqual(self.promotions, 1)

    def test_publishing_requires_visibility_in_the_account_session(self):
        with self.assertRaises(SyncSafetyError):
            self._sync(watched=True, publish_home=True, publish_section=SimpleNamespace(collections=lambda: []))
        self.assertEqual(self.promotions, 0)


if __name__ == "__main__":
    unittest.main()
