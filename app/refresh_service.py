from __future__ import annotations

import asyncio
import logging
from typing import Any

from .collection_manager import synchronize
from .collection_scanner import scan_collections
from .config import AppConfig
from .plex_client import connect, get_movie_section

logger = logging.getLogger(__name__)


class RefreshService:
    """Single-worker, in-process refresh queue with burst debounce."""

    def __init__(self, config: AppConfig, token: str):
        self.config = config
        self.token = token
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        self._worker: asyncio.Task[None] | None = None
        self.last_result: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.plex_connected = False
        self.is_refreshing = False
        self._plex_accounts_logged = False

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="plex-refresh-worker")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass

    def enqueue(self, reason: str) -> bool:
        try:
            self._queue.put_nowait(reason)
            logger.info("Refresh queued reason=%s", reason)
            return True
        except asyncio.QueueFull:
            logger.info("Refresh coalesced reason=%s", reason)
            return False

    async def _run(self) -> None:
        while True:
            reason = await self._queue.get()
            delay = self.config.webhook.debounce_seconds
            if delay:
                await asyncio.sleep(delay)
            # Collapse requests received during the debounce window. A request
            # arriving while refresh() runs remains queued for a subsequent run.
            reasons = [reason]
            while True:
                try:
                    reasons.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            reason_text = ",".join(dict.fromkeys(reasons))
            logger.info("Refresh started reasons=%s", reason_text)
            self.is_refreshing = True
            try:
                result = await asyncio.to_thread(self.refresh)
                self.last_result = result
                self.last_error = None
                self.plex_connected = True
                logger.info(
                    "REFRESH COMPLETE | scanned=%d | recommendations=%d | capped=%d | add=%d | remove=%d | dry_run=%s | created=%s | home_published=%s",
                    result["collections_scanned"],
                    result["recommendation_count"],
                    result["capped_count"],
                    result["addition_count"],
                    result["removal_count"],
                    result["dry_run"],
                    result["created"],
                    result["published_home"],
                )
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("Refresh failed reasons=%s", reason_text)
            finally:
                self.is_refreshing = False
                for _ in reasons:
                    self._queue.task_done()

    def refresh(self) -> dict[str, Any]:
        logger.info("Plex refresh scan starting account=%s", self.config.account.name)
        last_error: Exception | None = None
        for attempt, delay in enumerate((0, 2, 5), start=1):
            if delay:
                import time
                time.sleep(delay)
            try:
                self.plex_connected = False
                server = connect(self.config, self.token)
                self.plex_connected = True
                self._log_plex_accounts(server)
                section = get_movie_section(server, self.config)
                scanned = scan_collections(section, self.config)
                report = synchronize(section, scanned, self.config)
                return {
                    "dry_run": report.dry_run,
                    "created": report.created,
                    "collections_scanned": len(scanned),
                    "recommendation_count": len(report.recommendations),
                    "capped_count": report.truncated,
                    "addition_count": len(report.additions),
                    "removal_count": len(report.removals),
                    "published_home": report.published_home,
                }
            except Exception as exc:
                last_error = exc
                logger.warning("Plex refresh attempt=%d failed: %s", attempt, exc)
        assert last_error is not None
        raise last_error

    def _log_plex_accounts(self, server) -> None:
        """Log visible Plex account IDs once, to help configure the account filter."""
        if self._plex_accounts_logged:
            return
        try:
            accounts = sorted(server.systemAccounts(), key=lambda account: (account.name or "").casefold())
        except Exception as exc:
            logger.warning("Unable to list Plex users and IDs: %s", exc)
            self._plex_accounts_logged = True
            return

        logger.info("PLEX USERS | count=%d", len(accounts))
        for account in accounts:
            logger.info("  PLEX USER | name=%r | id=%s", account.name, account.id)
        self._plex_accounts_logged = True
