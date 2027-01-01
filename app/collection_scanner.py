from __future__ import annotations

import logging
from typing import Any

from .config import AppConfig
from .ordering import order_movies

logger = logging.getLogger(__name__)

SourceCollection = tuple[str, list[Any], dict[str, bool], str, list[Any] | None, frozenset[str]]


class ScanError(RuntimeError):
    """The scan returned data that is unsafe to use; automatic retries pause."""


class ScanRequestError(RuntimeError):
    """A Plex request failed during the scan; the refresh is retried."""


def _labels(collection: Any) -> list[str]:
    result = []
    for label in getattr(collection, "labels", []) or []:
        value = getattr(label, "tag", None) or getattr(label, "title", None) or str(label)
        result.append(str(value))
    return result


def _custom_order(config: AppConfig, collection: Any) -> list[Any] | None:
    entries = config.ordering.custom.get(str(collection.title))
    return list(entries) if entries is not None else None


def scan_collections(section: Any, config: AppConfig) -> list[SourceCollection]:
    try:
        collections = section.collections()
    except Exception as exc:
        raise ScanRequestError("Unable to enumerate source collections") from exc

    logger.debug("COLLECTION SCAN START | collections=%d", len(collections))
    scanned: list[SourceCollection] = []
    ignored_label = config.settings.ignore_collection_label.strip().casefold()
    output_names = {account.output_collection.strip().casefold() for account in config.accounts} | set(config.excluded_outputs)
    default_mode = config.ordering.default
    for collection in collections:
        name = str(getattr(collection, "title", ""))
        if name.strip().casefold() in output_names:
            logger.info("Skipping collection=%r reason=output collection", name)
            continue
        labels = frozenset(label.strip().casefold() for label in _labels(collection))
        if ignored_label and ignored_label in labels:
            logger.info("Skipping collection=%r reason=exclusion label", name)
            continue
        try:
            movies = collection.items()
        except Exception as exc:
            raise ScanRequestError(f"Unable to read members of collection {name!r}") from exc
        expected = getattr(collection, "childCount", None)
        if expected is not None and int(expected) != len(movies):
            raise ScanError(f"Incomplete member list for collection {name!r}: expected {expected}, got {len(movies)}")
        if len(movies) < config.settings.minimum_collection_size:
            logger.info("Skipping collection=%r reason=below minimum size count=%d", name, len(movies))
            continue
        if any(getattr(movie, "type", "movie") != "movie" for movie in movies):
            raise ScanError(f"Collection {name!r} contains a non-movie item")

        custom = _custom_order(config, collection)
        mode = "custom" if custom is not None else default_mode
        ordered = order_movies(movies, mode, custom)
        for movie in ordered:
            key = str(getattr(movie, "ratingKey", ""))
            if not key:
                raise ScanError(f"Movie without ratingKey in collection {name!r}")
        logger.info("Scanned collection=%r movies=%d", name, len(ordered))
        scanned.append((name, ordered, {}, mode, custom, labels))
        logger.debug("COLLECTION SCAN ITEM | movies=%d | ordering=%s | labels=%d",
                     len(ordered), mode, len(labels))
    logger.debug("COLLECTION SCAN COMPLETE | eligible=%d | total=%d", len(scanned), len(collections))
    return scanned
