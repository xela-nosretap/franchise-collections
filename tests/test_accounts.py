from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.config import AccountConfig
from app.plex_client import PlexAccountNotFound, account_directory, for_account, get_movie_section
from app.refresh_service import RefreshService
from tests.test_service import _make_config


class FakeServer:
    """An owner connection whose switchUser returns a session per Plex user."""

    machineIdentifier = "srv"

    def __init__(self, users=(), sessions=None, token="owner-token"):
        self._users = [SimpleNamespace(id=uid, title=f"User {uid}") for uid in users]
        self._sessions = sessions or {}
        self._token = token
        self.history_calls = []

    def myPlexAccount(self):
        return SimpleNamespace(users=lambda: self._users)

    def switchUser(self, user):
        return self._sessions[user.id]

    def systemAccounts(self):
        return []

    def history(self, **kwargs):
        self.history_calls.append(kwargs)
        return []


class AccountSwitchingTests(unittest.TestCase):
    def test_owner_uses_existing_connection(self):
        server = FakeServer()
        self.assertIs(for_account(server, 1, 27351), server)

    def test_user_is_found_by_user_id_or_plex_user_id(self):
        sam, kim = FakeServer(token="sam"), FakeServer(token="kim")
        server = FakeServer(users=(20, 30), sessions={20: sam, 30: kim})
        self.assertEqual(set(account_directory(server)), {20, 30})
        self.assertIs(for_account(server, 20), sam)
        self.assertIs(for_account(server, 20, 30), kim)

    def test_unknown_user_and_missing_session_token_are_rejected(self):
        server = FakeServer(users=(20,), sessions={20: FakeServer(token=None)})
        with self.assertRaises(PlexAccountNotFound):
            for_account(server, 99)
        with self.assertRaises(ValueError):
            for_account(server, 20)

    def test_movie_section_must_be_a_movie_library(self):
        config = _make_config("unused")
        for kind, valid in (("movie", True), ("show", False)):
            section = SimpleNamespace(type=kind)
            server = SimpleNamespace(library=SimpleNamespace(section=lambda name, found=section: found))
            if valid:
                self.assertIs(get_movie_section(server, config), section)
            else:
                with self.assertRaises(ValueError):
                    get_movie_section(server, config)


class RefreshAccountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = _make_config(str(Path(tmp.name) / "db.sqlite"))
        sam = AccountConfig("Sam", 20, "Continue Watching - Sam", True, 5, False)
        self.config = replace(config, accounts=(*config.accounts, sam))

    def _movies(self, watched):
        date = datetime(2026, 1, 1, tzinfo=timezone.utc)
        return [SimpleNamespace(ratingKey=k, title=f"Movie {k}", year=2000 + k, type="movie",
                                isWatched=k in watched, lastViewedAt=date if k in watched else None)
                for k in (1, 2, 3)]

    def _server(self, watched, **kwargs):
        server = FakeServer(**kwargs)
        movies = self._movies(watched)
        server.section = SimpleNamespace(
            key=1, all=lambda: movies,
            collections=lambda: [SimpleNamespace(title="Saga", labels=[], childCount=3, items=lambda: movies)],
        )
        return server

    def _refresh(self, server, pending):
        service = RefreshService(self.config, "token")
        with (
            patch("app.refresh_service.connect", return_value=server),
            patch("app.refresh_service.get_movie_section", side_effect=lambda s, config: s.section),
        ):
            return service, service._refresh_batch(pending, False)

    def test_owner_discovery_retries_and_routes_webhooks_to_local_account(self):
        import json

        from fastapi.testclient import TestClient
        from app.api import create_app

        owner = self._server({1}, users=(20,), sessions={20: self._server({2}, token="sam")})
        app = create_app(self.config, "token", "secret")
        with (
            patch("app.api.RefreshService.start"),
            TestClient(app) as client,
            patch("app.refresh_service.connect", return_value=owner),
            patch("app.refresh_service.get_movie_section", return_value=owner.section),
            patch.object(owner, "myPlexAccount", side_effect=[
                ConnectionError("offline"), owner.myPlexAccount(), SimpleNamespace(id="45678"),
            ]) as lookup,
        ):
            service = app.state.refresh_service
            for expected in (None, 45678, 45678):
                results, errors = service._refresh_batch({1: None}, False)
                self.assertIn(1, results)
                self.assertFalse(errors)
                self.assertEqual(service.owner_plex_id, expected)
            # Two owner lookups and one shared-user directory lookup at startup.
            self.assertEqual(lookup.call_count, 3)
            for incoming, local in ((45678, 1), (1, 1), (20, 20)):
                service._pending.clear()
                payload = {"event": "media.scrobble", "Account": {"id": incoming},
                           "Server": {"uuid": owner.machineIdentifier},
                           "Metadata": {"type": "movie", "ratingKey": "2"}}
                response = client.post("/webhook/plex/secret", data={"payload": json.dumps(payload)})
                self.assertEqual(response.json()["status"], "queued")
                self.assertEqual(service._pending, {local: {"2"}})

    def test_each_account_uses_its_own_watch_state(self):
        sam = self._server({1, 2}, token="sam")
        owner = self._server({1}, users=(20,), sessions={20: sam})
        _, (results, errors) = self._refresh(owner, {1: None, 20: None})
        self.assertEqual(errors, {})
        picked = {uid: [row[1] for row in report.recommendations] for uid, report in results.items()}
        self.assertEqual(picked, {1: ["Movie 2"], 20: ["Movie 3"]})

    def test_missing_account_does_not_block_the_others(self):
        owner = self._server({1}, users=())
        service, (results, errors) = self._refresh(owner, {1: None, 20: None})
        self.assertEqual(set(results), {1})
        self.assertEqual(set(errors), {20})
        self.assertEqual(service._paused_accounts, {20})


class HealthTests(unittest.TestCase):
    def test_one_account_succeeding_does_not_hide_another_failing(self):
        from fastapi.testclient import TestClient

        from app.api import create_app
        from app.collection_manager import SyncReport

        report = SyncReport(True, False, (), (), (), 0, False)
        with tempfile.TemporaryDirectory() as tmp:
            config = _make_config(str(Path(tmp) / "db.sqlite"))
            sam = AccountConfig("Sam", 20, "Continue Watching - Sam", True, 5, False)
            app = create_app(replace(config, accounts=(*config.accounts, sam)), "token", "secret")
            with patch("app.api.RefreshService.start"), TestClient(app) as client:
                service = app.state.refresh_service
                service.plex_connected = True

                def health():
                    body = client.get("/health").json()
                    return body, {uid: entry["status"] for uid, entry in body["accounts"].items()}

                self.assertEqual(health()[1], {"1": "pending", "20": "pending"})

                service._record_outcome({1: report}, {20: "no session"})
                service._record_outcome({1: report}, {})
                body, statuses = health()
                self.assertEqual(statuses, {"1": "ok", "20": "error"})
                self.assertEqual((body["status"], body["last_error"]), ("degraded", "20: no session"))
                self.assertEqual(body["accounts"]["20"]["error"], "no session")
                self.assertIsNotNone(body["accounts"]["1"]["last_success"])

                service._record_outcome({20: report}, {})
                body, statuses = health()
                self.assertEqual(statuses, {"1": "ok", "20": "ok"})
                self.assertEqual((body["status"], body["last_error"]), ("ok", None))
                self.assertEqual(set(body["last_refresh_summary"]), {"1", "20"})

                # A later failure keeps the time of the last success.
                service._record_outcome({}, {20: ""})
                body, statuses = health()
                self.assertEqual((body["status"], statuses["20"]), ("degraded", "error"))
                self.assertIsNotNone(body["accounts"]["20"]["last_success"])

    def test_plex_stays_connected_while_a_refresh_reconnects(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = RefreshService(_make_config(str(Path(tmp) / "db.sqlite")), "token")
            service.plex_connected = True
            seen = []

            def connecting(*args):
                seen.append(service.plex_connected)
                raise ConnectionError("down")

            with patch("app.refresh_service.connect", side_effect=connecting), self.assertRaises(ConnectionError):
                service._refresh_batch({1: None}, False)
            self.assertEqual(seen, [True])
            self.assertFalse(service.plex_connected)


class QueueTests(unittest.TestCase):
    def test_events_merge_into_pending_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = RefreshService(_make_config(str(Path(tmp) / "db.sqlite")), "token")
            steps = (
                (("webhook", 1, "10"), True, {1: {"10"}}),
                (("webhook", 1, "10"), False, {1: {"10"}}),
                (("webhook", 1, "11"), True, {1: {"10", "11"}}),
                (("webhook", 99, "12"), False, {1: {"10", "11"}}),
                (("manual",), True, {1: None}),
                (("webhook", 1, "13"), False, {1: None}),
            )
            for args, accepted, pending in steps:
                with self.subTest(args=args):
                    self.assertEqual(service.enqueue(*args), accepted)
                    self.assertEqual(service._pending, pending)


class RetryTests(unittest.TestCase):
    def _service(self, tmp):
        return RefreshService(_make_config(str(Path(tmp) / "db.sqlite")), "token")

    def test_backoff_doubles_to_a_limit_and_resets_after_success(self):
        async def scenario(tmp):
            service = self._service(tmp)
            loop = asyncio.get_running_loop()
            delays = []
            for _ in range(7):
                before = loop.time()
                service._schedule_retries({1}, set())
                delays.append(round(service._retries[1][1] - before))
            self.assertEqual(delays, [30, 60, 120, 240, 480, 900, 900])
            service._schedule_retries(set(), {1})
            self.assertEqual(service._retries, {})
            self.assertIsNone(service._retry_handle)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(tmp))

    def test_due_retry_queues_a_full_refresh_and_keeps_its_attempt_count(self):
        async def scenario(tmp):
            service = self._service(tmp)
            service._retries = {1: (3, asyncio.get_running_loop().time() - 1)}
            service._retry_due()
            self.assertEqual(service._pending, {1: None})
            self.assertEqual(service._retries[1][0], 3)
            self.assertIsNone(service._retry_handle)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(tmp))

    def test_failed_scan_request_retries_but_unsafe_scan_data_pauses(self):
        def unreachable():
            raise ConnectionError("read timed out")

        async def scenario(tmp, items, retried):
            service = self._service(tmp)
            collection = SimpleNamespace(title="Saga", labels=[], childCount=2, items=items)
            section = SimpleNamespace(key=1, collections=lambda: [collection])
            with (
                patch("app.refresh_service.connect", return_value=FakeServer()),
                patch("app.refresh_service.get_movie_section", return_value=section),
            ):
                service.start()
                try:
                    service.enqueue("startup")
                    for _ in range(200):
                        if service.last_error and not service.is_refreshing:
                            break
                        await asyncio.sleep(0.01)
                    self.assertIn("Saga", service.last_error)
                    self.assertEqual(service._retry_handle is not None, retried)
                    self.assertEqual(service._paused_accounts, set() if retried else {1})
                finally:
                    await service.stop()

        for items, retried in ((unreachable, True), (lambda: [], False)):
            with self.subTest(retried=retried), tempfile.TemporaryDirectory() as tmp:
                asyncio.run(scenario(tmp, items, retried))


if __name__ == "__main__":
    unittest.main()
