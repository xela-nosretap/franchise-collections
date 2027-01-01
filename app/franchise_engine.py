from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from .ordering import order_movies

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class Recommendation:
    collection: str
    movie: Any
    last_watched_at: datetime | None = None


def choose_recommendation(collection_name: str, movies: Iterable[Any], watched: dict[str, bool], mode: str = "release_date", custom: list[Any] | None = None, watched_dates: dict[str, datetime | None] | None = None) -> Recommendation | None:
    ordered = order_movies(list(movies), mode, custom)
    if not ordered:
        logger.debug("RECOMMENDATION SKIPPED | reason=empty collection")
        return None
    keys = [str(getattr(item, "ratingKey", "")) for item in ordered]
    if not any(watched.get(key, False) for key in keys):
        logger.debug("RECOMMENDATION SKIPPED | reason=no watched movies | movies=%d", len(keys))
        return None
    next_movie = next((item for item, key in zip(ordered, keys, strict=True) if not watched.get(key, False)), None)
    if next_movie is None:
        logger.debug("RECOMMENDATION SKIPPED | reason=all watched | movies=%d", len(keys))
        return None
    viewed_dates = []
    for item, key in zip(ordered, keys, strict=True):
        if not watched.get(key, False):
            continue
        value = watched_dates.get(key) if watched_dates is not None else getattr(item, "lastViewedAt", None)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            viewed_dates.append(value)
    most_recent = max(viewed_dates) if viewed_dates else None
    logger.debug("RECOMMENDATION FOUND | movies=%d | watched=%d | timestamp_available=%s",
                 len(keys), sum(bool(watched.get(key, False)) for key in keys), most_recent is not None)
    return Recommendation(collection=collection_name, movie=next_movie, last_watched_at=most_recent)


def calculate_recommendations(collections: Iterable[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]], watched_dates: dict[str, datetime | None] | None = None) -> list[Recommendation]:
    recommendations = []
    for name, movies, watched, mode, custom in collections:
        result = choose_recommendation(name, movies, watched, mode, custom, watched_dates)
        if result is not None:
            recommendations.append(result)
    # Newest franchise activity first. Missing Plex watch timestamps sort last;
    # franchise name and movie rating key make ties deterministic.
    return sorted(
        recommendations,
        key=lambda result: (
            result.last_watched_at is None,
            -(result.last_watched_at.timestamp()) if result.last_watched_at else 0,
            result.collection.casefold(),
            str(getattr(result.movie, "ratingKey", "")),
        ),
    )
