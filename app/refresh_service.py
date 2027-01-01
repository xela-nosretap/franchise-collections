from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from plexapi.exceptions import NotFound

from .collection_manager import SyncSafetyError, synchronize
from .collection_scanner import ScanError, SourceCollection, scan_collections
from .config import AppConfig
from .plex_client import PlexAccountNotFound, account_directory, connect, for_account, get_movie_section
from .watch_history import watched_by_configured_account
from .viewing_store import ViewingStore

logger = logging.getLogger(__name__)


def _state(movie: Any) -> tuple[bool, datetime | None]:
    watched = watched_by_configured_account(movie)
    date = getattr(movie, "lastViewedAt", None) if watched else None
    if not isinstance(date, datetime):
        date = None
    elif date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return watched, date


def _fill_missing_dates(
    server,
    uid: int,
    states: dict[str, tuple[bool, datetime | None]],
    targeted: bool = False,
    known_missing: set[str] | None = None,
) -> None:
    if known_missing is not None:
        # Stop remembering keys that are no longer watched or already have a date.
        for key, (watched, date) in states.items():
            if not watched or date is not None:
                known_missing.discard(key)
    missing = {
        key for key, (watched, date) in states.items()
        if watched and date is None and (known_missing is None or key not in known_missing)
    }
    if not missing:
        return
    try:
        # History is ordered newest first. A manually marked movie may have
        # no history entry, in which case its timestamp remains unknown.
        if targeted or len(missing) <= 10:
            entries = (entry for key in tuple(missing) for entry in server.history(accountID=uid, ratingKey=key, maxresults=1))
        else:
            entries = server.history(accountID=uid)
        for entry in entries:
            key = str(getattr(entry, "ratingKey", ""))
            date = getattr(entry, "viewedAt", None)
            if key in missing and isinstance(date, datetime):
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                states[key] = (True, date)
                missing.remove(key)
                if not missing:
                    break
        if known_missing is not None and missing:
            known_missing.update(missing)
    except Exception as exc:
        logger.warning("Unable to read viewing history for account %s: %s", uid, exc)


class RefreshService:
    """Serialize refreshes and retain pending work for each account."""

    def __init__(self, config: AppConfig, token: str):
        self.config = config
        self.token = token
        self.store = ViewingStore(config.cache.database, config.cache.recover_readonly_database)
        self._accounts = {account.user_id: account for account in config.accounts}
        # None means a full reconciliation, a set means refresh those movies.
        self._pending: dict[int, set[str] | None] = {}
        self._force = False
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._timer: asyncio.Task | None = None
        self._topology: list[SourceCollection] | None = None
        self._signature: tuple[Any, ...] | None = None
        self._cached_at = 0.0
        self._rescan_due = False
        self._plex_accounts_logged = False
        self._directory_logged = False
        self._paused_accounts: set[int] = set()
        self._retries: dict[int, tuple[int, float]] = {}
        self._retry_handle: asyncio.TimerHandle | None = None
        self._unavailable_movies: dict[int, set[str]] = {}
        self._missing_history: dict[int, set[str]] = {}
        self.last_result: dict[int, Any] | None = None
        self.last_error: str | None = None
        # Latest outcome per account, kept until that account is refreshed again.
        self.account_errors: dict[int, str] = {}
        self.last_success: dict[int, datetime] = {}
        self.plex_connected = False
        self.server_uuid: str | None = None
        self.owner_plex_id: int | None = None
        self.is_refreshing = False

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="plex-refresh-worker")
            self._timer = asyncio.create_task(self._periodic(), name="plex-reconciliation-timer")

    async def stop(self) -> None:
        if self._retry_handle:
            self._retry_handle.cancel()
            self._retry_handle = None
        self._retries.clear()
        for task in (self._timer, self._worker):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    def enqueue(self, reason: str, user_id: int | None = None, movie_key: str | None = None, force: bool = False) -> bool:
        ids = self._accounts if user_id is None else (user_id,)
        accepted = False
        for uid in ids:
            if uid not in self._accounts:
                continue
            keys = {movie_key} if movie_key and movie_key.isdigit() else None
            if uid not in self._pending:
                self._pending[uid] = keys
                accepted = True
                continue
            queued = self._pending[uid]
            if queued is None:
                continue
            if keys is None:
                self._pending[uid] = None
                accepted = True
            else:
                before = len(queued)
                queued.update(keys)
                accepted |= len(queued) != before
        self._force |= force
        logger.debug("REFRESH QUEUE | pending_accounts=%d | force=%s | targeted=%s",
                     len(self._pending), self._force, movie_key is not None)
        if self._pending:
            self._wake.set()
        logger.info("Refresh %s reason=%s user_id=%s", "queued" if accepted else "coalesced", reason, user_id or "all")
        return accepted

    async def _periodic(self) -> None:
        while True:
            await asyncio.sleep(self.config.cache.reconcile_interval_minutes * 60)
            self.enqueue("scheduled reconciliation", force=True)

    def _schedule_retries(self, failed: set[int], completed: set[int]) -> None:
        loop = asyncio.get_running_loop()
        for uid in completed | self._paused_accounts:
            self._retries.pop(uid, None)
        for uid in failed - self._paused_accounts:
            attempt = self._retries.get(uid, (0, 0))[0] + 1
            self._retries[uid] = (attempt, loop.time() + min(900, 30 * 2 ** min(attempt - 1, 5)))
        if self._retry_handle:
            self._retry_handle.cancel()
            self._retry_handle = None
        finite = [due for _, due in self._retries.values() if due != float("inf")]
        if finite:
            self._retry_handle = loop.call_at(min(finite), self._retry_due)

    def _retry_due(self) -> None:
        self._retry_handle = None
        now = asyncio.get_running_loop().time()
        for uid, (_, due) in list(self._retries.items()):
            if due <= now:
                # Keep the attempt count until the next refresh succeeds.
                self._retries[uid] = (self._retries[uid][0], float("inf"))
                self.enqueue("retry", uid)
        finite = [due for _, due in self._retries.values() if due != float("inf")]
        if finite:
            self._retry_handle = asyncio.get_running_loop().call_at(min(finite), self._retry_due)

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            await asyncio.sleep(self.config.webhook.debounce_seconds)
            pending, force = self._pending, self._force
            self._pending, self._force = {}, False
            self._wake.clear()
            self.is_refreshing = True
            results: dict[int, Any] = {}
            errors: dict[int, str] = {}
            try:
                results, errors = await asyncio.to_thread(self._refresh_batch, pending, force)
            except (ScanError, SyncSafetyError) as exc:
                logger.error("Refresh paused: %s", exc)
                self._paused_accounts.update(pending)
                results, errors = {}, {uid: str(exc) for uid in pending}
            except Exception as exc:
                logger.exception("Refresh batch failed")
                results, errors = {}, {uid: str(exc) for uid in pending}
            finally:
                self.is_refreshing = False
            self._record_outcome(results, errors)
            # Retry failed accounts with a full reconciliation. Events received
            # while the worker was running remain in the pending dictionary.
            self._schedule_retries(set(errors), set(results))
            if self._rescan_due:
                self._rescan_due = False
                self.enqueue("collection cache expired")

    def _record_outcome(self, results: dict[int, Any], errors: dict[int, str]) -> None:
        """Merge a batch into the status of each account it covered."""
        now = datetime.now(timezone.utc)
        for uid in results:
            self.account_errors.pop(uid, None)
            self.last_success[uid] = now
        # Some exceptions have no message, but must still be reported.
        self.account_errors.update({uid: error or "unknown error" for uid, error in errors.items()})
        if results:
            self.last_result = {**(self.last_result or {}), **results}
        self.last_error = "; ".join(f"{uid}: {error}" for uid, error in sorted(self.account_errors.items())) or None

    def _refresh_batch(self, pending: dict[int, set[str] | None], force: bool):
        self._paused_accounts.difference_update(pending)
        try:
            server = connect(self.config, self.token)
        except Exception:
            self.plex_connected = False
            raise
        self.plex_connected = True
        if self.server_uuid != server.machineIdentifier:
            self._topology, self._signature = None, None
            self.owner_plex_id = None
        self.server_uuid = server.machineIdentifier
        self._log_plex_accounts(server)
        owner = self._accounts.get(1)
        if owner and owner.plex_user_id is None and self.owner_plex_id is None:
            # The configured token belongs to the server owner. Plex.tv uses
            # a different ID from the local history and system account APIs.
            try:
                plex_id = int(server.myPlexAccount().id)
                if plex_id <= 0:
                    raise ValueError("Invalid Plex account ID")
            except Exception:
                logger.warning("Owner webhook ID lookup failed. Retrying on the next refresh.")
            else:
                self.owner_plex_id = plex_id
                logger.info("OWNER WEBHOOK | user_id=1 | plex_user_id=%s", plex_id)
        section = get_movie_section(server, self.config)
        scope = f"{server.machineIdentifier}:{section.key}"
        cache_age = time.monotonic() - self._cached_at
        cache_expired = cache_age >= self.config.cache.collection_ttl_minutes * 60
        logger.debug("COLLECTION CACHE | present=%s | age_seconds=%.1f | expired=%s | forced=%s",
                     self._topology is not None, cache_age, cache_expired, force)
        # A full scan is slow. Apply watched movies using the expired cache first,
        # then let the worker queue the scan as a separate refresh.
        targeted = all(keys is not None for keys in pending.values())
        self._rescan_due = cache_expired and targeted and not force and self._topology is not None
        if force or self._topology is None or (cache_expired and not self._rescan_due):
            topology = scan_collections(section, self.config)
            signature = tuple((name, tuple(str(movie.ratingKey) for movie in movies), mode, repr(custom), labels)
                              for name, movies, _, mode, custom, labels in topology)
            changed = signature != self._signature
            self._topology, self._signature = topology, signature
            self._cached_at = time.monotonic()
            if changed:
                # New or reordered franchises can affect every account.
                pending = {uid: None for uid in self._accounts}
                self._unavailable_movies.clear()
                logger.info("Collection structure changed; reconciling all accounts")
            logger.debug("COLLECTION CACHE REFRESHED | collections=%d | changed=%s", len(topology), changed)
        else:
            logger.debug("COLLECTION CACHE HIT | collections=%d | rescan_due=%s", len(self._topology), self._rescan_due)
        topology = self._topology
        results, errors = {}, {}
        users = None
        directory_error = None
        if any(uid != 1 for uid in pending):
            try:
                users = account_directory(server)
                if not self._directory_logged:
                    logger.info("PLEX ACCOUNT DIRECTORY | count=%d", len(users))
                    for uid, user in sorted(users.items()):
                        logger.info("  PLEX ACCOUNT | name=%r | plex_user_id=%s", user.title, uid)
                    self._directory_logged = True
            except Exception as exc:
                directory_error = exc
        for uid, keys in pending.items():
            account = self._accounts[uid]
            try:
                if uid != 1 and directory_error is not None:
                    raise directory_error
                user_server = for_account(server, uid, account.plex_user_id, users)
                user_section = get_movie_section(user_server, self.config)
                ignored_label = (account.ignore_collection_label or "").strip().casefold()
                account_topology = []
                for name, members, watched, mode, custom, labels in topology:
                    if ignored_label and ignored_label in labels:
                        logger.debug("ACCOUNT FRANCHISE SKIPPED | account=%r | franchise=%r | reason=account exclusion label | label=%r",
                                     account.name, name, account.ignore_collection_label)
                        continue
                    account_topology.append((name, members, watched, mode, custom))
                movies = {str(movie.ratingKey): movie for _, members, _, _, _ in account_topology for movie in members}
                states = self.store.read(scope, uid)
                unavailable = self._unavailable_movies.get(uid, set())
                logger.debug("VIEWING CACHE | source_movies=%d | cached=%d | unavailable=%d | full_refresh=%s",
                             len(movies), len(states), len(unavailable), keys is None or not movies.keys() <= states.keys() | unavailable)
                if keys is None or not movies.keys() <= states.keys() | unavailable:
                    # Read the account's library view once to obtain its watch state.
                    states = {str(movie.ratingKey): _state(movie) for movie in user_section.all()
                              if str(movie.ratingKey) in movies}
                    missing = movies.keys() - states.keys()
                    unavailable = set()
                    for key in sorted(missing):
                        try:
                            movie = user_server.fetchItem(f"/library/metadata/{key}")
                        except NotFound:
                            unavailable.add(key)
                            continue
                        if str(getattr(movie, "ratingKey", "")) != key:
                            raise ValueError(f"Unexpected movie returned for rating key {key}")
                        states[key] = _state(movie)
                    self._unavailable_movies[uid] = unavailable
                    if unavailable:
                        logger.warning(
                            "ACCOUNT MOVIES UNAVAILABLE | account=%r | count=%d",
                            account.name, len(unavailable),
                        )
                        for key in sorted(unavailable):
                            logger.warning("  UNAVAILABLE MOVIE | title=%r | rating_key=%s",
                                           getattr(movies[key], "title", key), key)
                    if force:
                        self._missing_history.pop(uid, None)
                    known_missing = self._missing_history.setdefault(uid, set())
                    _fill_missing_dates(server, uid, states, known_missing=known_missing)
                    self.store.save(scope, uid, states, replace=True)
                else:
                    updates = {}
                    removed = set()
                    known_missing = self._missing_history.setdefault(uid, set())
                    for key in (keys & movies.keys()) - unavailable:
                        try:
                            movie = user_server.fetchItem(f"/library/metadata/{key}")
                        except NotFound:
                            unavailable.add(key)
                            states.pop(key, None)
                            removed.add(key)
                            known_missing.discard(key)
                            self._unavailable_movies[uid] = unavailable
                            logger.warning("UNAVAILABLE MOVIE | account=%r | title=%r | rating_key=%s",
                                           account.name, getattr(movies[key], "title", key), key)
                            continue
                        if str(getattr(movie, "ratingKey", "")) != key:
                            raise ValueError(f"Unexpected movie returned for rating key {key}")
                        updates[key] = _state(movie)
                        known_missing.discard(key)
                    _fill_missing_dates(server, uid, updates, targeted=True, known_missing=known_missing)
                    self.store.save(scope, uid, updates, replace=False)
                    self.store.delete(scope, uid, removed)
                    states.update(updates)
                scanned = []
                protected = set()
                for name, members, _, mode, custom in account_topology:
                    member_keys = {str(m.ratingKey) for m in members}
                    if member_keys & unavailable:
                        protected.update(member_keys)
                        logger.warning("ACCOUNT FRANCHISE SKIPPED | account=%r | franchise=%r | unavailable_keys=%s",
                                       account.name, name, sorted(member_keys & unavailable))
                        continue
                    scanned.append((name, members, {key: states[key][0] for key in member_keys}, mode, custom))
                if protected:
                    logger.warning("ACCOUNT FRANCHISES SKIPPED | account=%r | reason=unavailable movies | protected_movies=%d",
                                   account.name, len(protected))
                dates = {key: state[1] for key, state in states.items()}
                settings = replace(self.config.settings, output_collection=account.output_collection,
                                   dry_run=account.dry_run, max_collection_items=account.max_collection_items,
                                   publish_home=account.publish_home, sort_title=account.sort_title)
                account_config = replace(self.config, settings=settings)
                report = synchronize(section, scanned, account_config, dates, account.name, user_section, protected)
                results[uid] = report
                logger.info("ACCOUNT REFRESH COMPLETE | name=%r | id=%s | recommendations=%d | add=%d | remove=%d | dry_run=%s",
                            account.name, uid, len(report.recommendations), len(report.additions), len(report.removals), report.dry_run)
            except (PlexAccountNotFound, SyncSafetyError) as exc:
                self._paused_accounts.add(uid)
                errors[uid] = str(exc)
                logger.error("Account refresh skipped name=%r user_id=%s: %s; automatic retry paused until the next refresh", account.name, uid, exc)
            except Exception as exc:
                errors[uid] = str(exc)
                logger.exception("Account refresh failed name=%r id=%s", account.name, uid)
        return results, errors

    def _log_plex_accounts(self, server) -> None:
        if self._plex_accounts_logged:
            return
        try:
            accounts = sorted(server.systemAccounts(), key=lambda account: (account.name or "").casefold())
        except Exception as exc:
            logger.warning("Unable to list Plex users and IDs: %s", exc)
        else:
            logger.info("PLEX SERVER ACCOUNTS | count=%d", len(accounts))
            for account in accounts:
                logger.info("  PLEX SERVER ACCOUNT | name=%r | user_id=%s", account.name, account.id)
        self._plex_accounts_logged = True
