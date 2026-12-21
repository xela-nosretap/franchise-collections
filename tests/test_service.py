from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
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
                    self.assertEqual(service.last_error, "plex down")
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


class ApiTests(unittest.TestCase):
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

                # Empty Bearer header must not clobber a valid X-Refresh-Token.
                res = client.post(
                    "/refresh",
                    headers={"X-Refresh-Token": "secret123", "Authorization": "Bearer   "},
                )
                self.assertEqual(res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
