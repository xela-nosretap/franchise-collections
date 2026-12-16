from __future__ import annotations

import logging
from typing import Any

from .config import AppConfig
from .ordering import order_movies
from .watch_history import watched_by_configured_account

logger = logging.getLogger(__name__)


class ScanError(RuntimeError):
    pass


def _labels(collection: Any) -> list[str]:
    result = []
    for label in getattr(collection, "labels", []) or []:
        value = getattr(label, "tag", None) or getattr(label, "title", None) or str(label)
        result.append(str(value))
    return result


def _custom_order(config: AppConfig, collection: Any) -> list[Any] | None:
    entries = config.ordering.custom.get(str(collection.title))
    return list(entries) if entries is not None else None


def scan_collections(section: Any, config: AppConfig) -> list[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]]:
    try:
        collections = section.collections()
    except Exception as exc:
        raise ScanError("Unable to enumerate source collections") from exc

    scanned = []
    ignored_label = config.settings.ignore_collection_label.strip().casefold()
    output_name = config.settings.output_collection.strip().casefold()
    default_mode = config.ordering.default
    for collection in collections:
        name = str(getattr(collection, "title", ""))
        if name.strip().casefold() == output_name:
            logger.info("Skipping collection=%r reason=output collection", name)
            continue
        if any(label.strip().casefold() == ignored_label for label in _labels(collection)):
            logger.info("Skipping collection=%r reason=exclusion label", name)
            continue
        try:
            movies = collection.items()
        except Exception as exc:
            raise ScanError(f"Unable to read members of collection {name!r}") from exc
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
        watched: dict[str, bool] = {}
        for movie in ordered:
            key = str(getattr(movie, "ratingKey", ""))
            if not key:
                raise ScanError(f"Movie without ratingKey in collection {name!r}")
            try:
                watched[key] = watched_by_configured_account(movie)
            except Exception as exc:
                raise ScanError(f"Unable to retrieve watched status for {getattr(movie, 'title', key)!r}") from exc
        logger.info("Scanned collection=%r movies=%d", name, len(ordered))
        scanned.append((name, ordered, watched, mode, custom))
    return scanned
