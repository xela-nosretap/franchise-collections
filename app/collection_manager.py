from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .config import AppConfig
from .franchise_engine import Recommendation, calculate_recommendations

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncReport:
    dry_run: bool
    created: bool
    additions: tuple[str, ...]
    removals: tuple[str, ...]
    recommendations: tuple[tuple[str, str, str | None], ...]
    truncated: int
    published_home: bool


class SyncSafetyError(RuntimeError):
    pass


def _id(item: Any) -> str:
    return str(getattr(item, "ratingKey", ""))


def _title(item: Any) -> str:
    return str(getattr(item, "title", _id(item)))


def _timestamp(recommendation: Recommendation) -> str | None:
    value = recommendation.last_watched_at
    return value.isoformat(timespec="seconds") if value is not None else None


def synchronize(section: Any, scanned: list[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]], config: AppConfig) -> SyncReport:
    ranked = calculate_recommendations(scanned)
    maximum = config.settings.max_collection_items
    selected = ranked if maximum is None else ranked[:maximum]
    truncated = len(ranked) - len(selected)
    desired: dict[str, Any] = {_id(result.movie): result.movie for result in selected}
    if not all(desired):
        raise SyncSafetyError("A recommended movie is missing a stable Plex ratingKey")

    outputs = [c for c in section.collections() if str(c.title).strip().casefold() == config.settings.output_collection.strip().casefold()]
    if len(outputs) > 1:
        raise SyncSafetyError("Multiple output collections with the configured name exist; refusing to choose")
    output = outputs[0] if outputs else None
    if output is not None and bool(getattr(output, "smart", False)):
        raise SyncSafetyError("The output collection is smart; refusing membership edits")

    current_items = output.items() if output else []
    current = {_id(item): item for item in current_items}
    add_ids = sorted(set(desired) - set(current))
    remove_ids = sorted(set(current) - set(desired))
    adds = tuple(_title(desired[key]) for key in add_ids)
    removes = tuple(_title(current[key]) for key in remove_ids)
    recommendation_rows = tuple((result.collection, _title(result.movie), _timestamp(result)) for result in selected)
    will_publish = bool(config.settings.publish_home)
    logger.info(
        "SYNC PLAN | output=%r | recommendations=%d | capped=%d | add=%d | remove=%d | max_collection_items=%s | dry_run=%s | publish_home=%s",
        config.settings.output_collection,
        len(selected),
        truncated,
        len(add_ids),
        len(remove_ids),
        maximum if maximum is not None else "unlimited",
        config.settings.dry_run,
        will_publish,
    )
    for index, (franchise, movie_title, last_watched) in enumerate(recommendation_rows, start=1):
        logger.info("RECOMMENDATION %03d | franchise=%r | movie=%r | last_watched=%s", index, franchise, movie_title, last_watched or "unknown")
    if config.settings.dry_run:
        for key in add_ids:
            logger.info("WOULD ADD | movie=%r | rating_key=%s", _title(desired[key]), key)
        for key in remove_ids:
            logger.info("WOULD REMOVE | movie=%r | rating_key=%s", _title(current[key]), key)
    if truncated:
        logger.info("COLLECTION CAP | omitted=%d | reason=lower franchise recency", truncated)

    created = False
    published_home = False
    if config.settings.dry_run:
        return SyncReport(True, False, adds, removes, recommendation_rows, truncated, False)

    if output is None:
        if desired:
            # PlexAPI requires at least one member when creating a regular collection.
            output = section.createCollection(config.settings.output_collection, items=list(desired.values()))
            created = True
            logger.info("CREATED OUTPUT | collection=%r | movies=%d", config.settings.output_collection, len(desired))
            for key in desired:
                logger.info("ADDED | movie=%r | rating_key=%s", _title(desired[key]), key)
        else:
            # A new empty regular collection cannot be created directly via PlexAPI.
            library_movies = section.all()
            if not library_movies:
                logger.warning("OUTPUT NOT CREATED | collection=%r | reason=library has no movies to seed it", config.settings.output_collection)
                return SyncReport(False, False, (), (), recommendation_rows, truncated, False)
            seed = library_movies[0]
            output = section.createCollection(config.settings.output_collection, items=[seed])
            output.removeItems([seed])
            created = True
            logger.info("CREATED EMPTY OUTPUT | collection=%r", config.settings.output_collection)
    else:
        if add_ids:
            output.addItems([desired[key] for key in add_ids])
            for key in add_ids:
                logger.info("ADDED | movie=%r | rating_key=%s", _title(desired[key]), key)
        if remove_ids:
            output.removeItems([current[key] for key in remove_ids])
            for key in remove_ids:
                logger.info("REMOVED | movie=%r | rating_key=%s", _title(current[key]), key)

    if desired:
        ordered_output_items = output.items()
        output_by_id = {_id(item): item for item in ordered_output_items}
        if set(output_by_id) != set(desired):
            raise SyncSafetyError("Output membership after changes does not match the desired set")
        actual_order = [_id(item) for item in ordered_output_items]
        desired_order = list(desired)
        if getattr(output, "collectionSort", None) != 2:
            output.sortUpdate(sort="custom")
        if actual_order != desired_order:
            previous = None
            for key in desired_order:
                output.moveItem(output_by_id[key], after=previous)
                previous = output_by_id[key]
            logger.info("REORDERED OUTPUT | items=%d | order=most-recently-watched-franchise-first", len(desired_order))

    if config.settings.publish_home:
        managed_hub = output.visibility()
        if not bool(getattr(managed_hub, "promotedToOwnHome", False)):
            managed_hub.promoteHome()
            logger.info("PUBLISHED HOME | collection=%r", config.settings.output_collection)
        published_home = True

    return SyncReport(False, created, adds, removes, recommendation_rows, truncated, published_home)
