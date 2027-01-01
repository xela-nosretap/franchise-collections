from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.collection_manager import SyncReport
from app.config import (
    AccountConfig,
    AppConfig,
    CacheConfig,
    LoggingConfig,
    OrderingConfig,
    PlexConfig,
    SettingsConfig,
    WebhookConfig,
    load_config,
)
from app.refresh_service import RefreshService, _fill_missing_dates


def _make_config(db_path: str) -> AppConfig:
    return AppConfig(
        plex=PlexConfig(url="http://localhost:32400", token_env="PLEX_TOKEN", library="Movies"),
        accounts=(AccountConfig("Primary", 1, "Continue Watching", True, 5, False),),
        webhook=WebhookConfig(debounce_seconds=0.0),
        settings=SettingsConfig(),
        ordering=OrderingConfig(),
        logging=LoggingConfig(),
        cache=CacheConfig(database=db_path),
        excluded_outputs=(),
    )


class ConfigValidationTests(unittest.TestCase):
    def _load(self, yaml_text: str) -> AppConfig:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(yaml_text, encoding="utf-8")
            return load_config(path)

    def test_rejects_invalid_plex_url_and_empty_name_and_bad_accounts_type(self):
        with self.assertRaises(ValueError):
            self._load("plex:\n  url: ftp://bad\naccounts:\n  - name: Alex\n    user_id: 1\n")
        with self.assertRaises(ValueError):
            self._load("plex:\n  url: http://localhost:32400\naccounts: {}\n")
        with self.assertRaises(ValueError):
            self._load("plex:\n  url: http://localhost:32400\naccounts:\n  - name: '   '\n    user_id: 1\n")
        with self.assertRaises(ValueError):
            self._load("plex:\n  url: http://localhost:32400\naccounts:\n  - name: Alex\n    user_id: 1\nlogging:\n  redact: 'false'\n")


class RefreshServiceTests(unittest.TestCase):
    def test_first_batch_exception_keeps_worker_alive_and_schedules_retry(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                service = RefreshService(_make_config(str(Path(tmp) / "db.sqlite")), "token")
                with patch.object(service, "_refresh_batch", side_effect=RuntimeError("plex down")):
                    service.start()
                    service.enqueue("startup")
                    await asyncio.sleep(0.05)
                    self.assertFalse(service._worker.done())
                    self.assertEqual(service.last_error, "1: plex down")
                    self.assertFalse(service.plex_connected)
                    self.assertIn(1, service._retries)
                    self.assertIsNotNone(service._retry_handle)
                    await service.stop()
                    self.assertIsNone(service._retry_handle)
                    self.assertEqual(service._retries, {})

        asyncio.run(scenario())

    def test_fill_missing_dates_skips_known_missing_keys(self):
        calls = []

        class FakeServer:
            def history(self, **kwargs):
                calls.append(kwargs)
                return []

        known_missing: set[str] = set()
        states = {"1": (True, None)}
        _fill_missing_dates(FakeServer(), 1, states, known_missing=known_missing)
        self.assertEqual(len(calls), 1)
        self.assertEqual(known_missing, {"1"})

        _fill_missing_dates(FakeServer(), 1, states, known_missing=known_missing)
        self.assertEqual(len(calls), 1)

        # Marking unwatched clears the cached miss.
        _fill_missing_dates(FakeServer(), 1, {"1": (False, None)}, known_missing=known_missing)
        self.assertEqual(known_missing, set())


    def test_expired_cache_is_used_for_scrobble_then_rescanned(self):
        async def scenario(db_path):
            config = _make_config(db_path)
            service = RefreshService(config, "token")
            movies = [SimpleNamespace(ratingKey=k, title=f"M{k}", isWatched=k == 1, lastViewedAt=None) for k in (1, 2)]
            topology = [("F", movies, {}, "title", None, frozenset())]
            section = SimpleNamespace(key=1, all=lambda: movies)
            server = SimpleNamespace(
                machineIdentifier="srv", systemAccounts=lambda: [], history=lambda **kwargs: [],
                fetchItem=lambda path: movies[int(path.rsplit("/", 1)[1]) - 1],
            )
            steps = []

            def scan(*args):
                steps.append("scan")
                return topology

            def sync(*args):
                steps.append("sync")
                return SyncReport(True, False, (), (), (), 0, False)

            async def settle(count):
                for _ in range(200):
                    if len(steps) >= count and not service.is_refreshing and not service._pending:
                        return
                    await asyncio.sleep(0.01)
                self.fail(f"refresh did not settle: {steps} {service.last_error}")

            with (
                patch("app.refresh_service.connect", return_value=server),
                patch("app.refresh_service.get_movie_section", return_value=section),
                patch("app.refresh_service.scan_collections", side_effect=scan),
                patch("app.refresh_service.synchronize", side_effect=sync),
            ):
                service.start()
                try:
                    service.enqueue("startup")
                    await settle(2)
                    self.assertEqual(steps, ["scan", "sync"])

                    steps.clear()
                    service._cached_at -= config.cache.collection_ttl_minutes * 60 + 1
                    service.enqueue("webhook", 1, "1")
                    await settle(3)
                    self.assertEqual(steps, ["sync", "scan", "sync"])

                    # The rescan renewed the cache, so it must not queue another.
                    steps.clear()
                    service.enqueue("webhook", 1, "1")
                    await settle(1)
                    await asyncio.sleep(0.05)
                    self.assertEqual(steps, ["sync"])
                finally:
                    await service.stop()

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(str(Path(tmp) / "db.sqlite")))


class ApiTests(unittest.TestCase):
    def test_webhook_filtering_and_logging(self):
        from fastapi.testclient import TestClient

        from app.api import create_app

        def body(event="media.scrobble", account_id=27351, media_type="movie", server="srv"):
            return {
                "event": event,
                "Account": {"id": account_id, "title": "owner"},
                "Server": {"uuid": server},
                "Metadata": {"ratingKey": "42", "title": "Bride of Chucky", "type": media_type, "librarySectionID": 2},
            }

        with tempfile.TemporaryDirectory() as tmp:
            config = _make_config(str(Path(tmp) / "db.sqlite"))
            config = replace(config, accounts=(replace(config.accounts[0], plex_user_id=27351),))
            app = create_app(config, "token", "secret123")
            with patch("app.api.RefreshService.start"), TestClient(app) as client:
                service = app.state.refresh_service
                service.server_uuid = "srv"

                def send(payload):
                    service._pending.clear()
                    with self.assertLogs("app.api", "DEBUG") as logs:
                        res = client.post("/webhook/plex/secret123", data={"payload": json.dumps(payload)})
                    self.assertEqual(res.status_code, 200)
                    self.assertEqual(len(logs.records), 1)
                    return res.json(), logs.records[0]

                for account_id in (1, 27351):
                    result, record = send(body(account_id=account_id))
                    self.assertEqual(result["status"], "queued")
                    self.assertEqual(service._pending, {1: {"42"}})
                    self.assertEqual(record.levelname, "INFO")
                    self.assertEqual(
                        record.getMessage(),
                        f"Webhook received | account='owner' | account_id={account_id} | event=media.scrobble | "
                        "media='Bride of Chucky' | media_type=movie | library_section_id=2 | server_uuid=srv | media_key=42",
                    )

                for payload, reason in (
                    (body(event="media.resume"), "event not handled"),
                    (body(event="media.pause", account_id=99), "event not handled"),
                    (body(account_id=99), "account mismatch"),
                    (body(server="other"), "wrong server"),
                    (body(media_type="episode"), "not a movie"),
                ):
                    result, record = send(payload)
                    self.assertEqual((result["status"], result["reason"]), ("ignored", reason))
                    self.assertEqual(service._pending, {})
                    self.assertEqual(record.levelname, "DEBUG")
                    self.assertIn(f"account_id={payload['Account']['id']} ", record.getMessage())
                    self.assertIn(f"reason={reason}", record.getMessage())

                self.assertEqual(client.post("/webhook/plex/wrong", data={"payload": "{}"}).status_code, 401)
                self.assertEqual(client.post("/webhook/plex/%C3%A9", data={"payload": "{}"}).status_code, 401)
                self.assertEqual(client.post("/webhook/plex/secret123", data={"payload": "{"}).status_code, 400)

    def test_health_degraded_and_bearer_fallback(self):
        from fastapi.testclient import TestClient

        from app.api import create_app

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_make_config(str(Path(tmp) / "db.sqlite")), "token", "secret123")
            with patch("app.api.RefreshService.start"), TestClient(app) as client:
                service = app.state.refresh_service
                service.plex_connected = False
                service.last_error = "boom"
                res = client.get("/health")
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json()["status"], "degraded")

                service.plex_connected = True
                service.last_error = None
                service.last_result = {
                    1: SyncReport(True, False, ("A",), (), (("F", "A", None),), 0, False)
                }
                res = client.get("/health")
                self.assertEqual(res.json()["status"], "ok")
                self.assertEqual(
                    res.json()["last_refresh_summary"],
                    {"1": {"recommendations": 1, "add": 1, "remove": 0, "dry_run": True}},
                )

                self.assertEqual(
                    res.json()["accounts"],
                    {"1": {"name": "Primary", "status": "pending", "last_success": None, "error": None}},
                )

                # Empty Bearer header must not clobber a valid X-Refresh-Token.
                res = client.post(
                    "/refresh",
                    headers={"X-Refresh-Token": "secret123", "Authorization": "Bearer   "},
                )
                self.assertEqual(res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
