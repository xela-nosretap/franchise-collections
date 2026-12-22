from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .config import AppConfig
from .franchise_engine import Recommendation, calculate_recommendations

logger = logging.getLogger(__name__)
CUSTOM_COLLECTION_SORT = 2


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


class IncompleteCollectionError(SyncSafetyError):
    pass


def _id(item: Any) -> str:
    return str(getattr(item, "ratingKey", ""))


def _title(item: Any) -> str:
    return str(getattr(item, "title", _id(item)))


def _strip_leading_article(title: str) -> str:
    lowered = title.casefold()
    for prefix in ("the ", "an ", "a "):
        if lowered.startswith(prefix):
            return title[len(prefix):]
    return title


def _sort_title_matches(current: str | None, desired: str, explicit: bool) -> bool:
    if current == desired:
        return True
    if not explicit and current is not None:
        return current == _strip_leading_article(desired)
    return False


def _timestamp(recommendation: Recommendation) -> str | None:
    value = recommendation.last_watched_at
    return value.isoformat(timespec="seconds") if value is not None else None


def synchronize(section: Any, scanned: list[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]], config: AppConfig, watched_dates: dict[str, datetime | None] | None = None, account_name: str = "Primary", publish_section: Any = None, protected: set[str] | None = None) -> SyncReport:
    ranked = calculate_recommendations(scanned, watched_dates)
    maximum = config.settings.max_collection_items
    unique_ranked: list[Recommendation] = []
    seen_ids: set[str] = set()
    duplicate_recommendations = 0
    for result in ranked:
        item_id = _id(result.movie)
        if item_id in seen_ids:
            duplicate_recommendations += 1
            continue
        unique_ranked.append(result)
        seen_ids.add(item_id)
    selected = unique_ranked if maximum is None else unique_ranked[:maximum]
    truncated = len(unique_ranked) - len(selected)
    desired: dict[str, Any] = {_id(result.movie): result.movie for result in selected}
    if not all(desired):
        raise SyncSafetyError("A recommended movie is missing a stable Plex ratingKey")

    outputs = [c for c in section.collections() if str(c.title).strip().casefold() == config.settings.output_collection.strip().casefold()]
    if len(outputs) > 1:
        raise SyncSafetyError("Multiple output collections with the configured name exist; refusing to choose")
    output = outputs[0] if outputs else None
    if output is not None and bool(getattr(output, "smart", False)):
        raise SyncSafetyError("The output collection is smart; refusing membership edits")
    explicit_sort_title = bool(config.settings.sort_title)
    sort_title = config.settings.sort_title or (str(output.title) if output is not None else config.settings.output_collection)
    current_sort_title = getattr(output, "titleSort", None) if output is not None else None
    if not _sort_title_matches(current_sort_title, sort_title, explicit_sort_title):
        action = "WOULD UPDATE SORT TITLE" if config.settings.dry_run else "SORT TITLE PLAN"
        logger.info("%s | collection=%r | current=%r | desired=%r", action, config.settings.output_collection, current_sort_title, sort_title)

    current_items = output.items() if output else []
    current = {_id(item): item for item in current_items}
    add_ids = sorted(set(desired) - set(current))
    remove_ids = sorted(set(current) - set(desired))
    protected_removals = set(remove_ids) & (protected or set())
    if protected_removals:
        raise IncompleteCollectionError(
            f"Keeping {len(protected_removals)} existing output items from incomplete franchises; "
            "synchronization paused until their source movies are available"
        )
    adds = tuple(_title(desired[key]) for key in add_ids)
    removes = tuple(_title(current[key]) for key in remove_ids)
    recommendation_rows = tuple((result.collection, _title(result.movie), _timestamp(result)) for result in selected)
    will_publish = bool(config.settings.publish_home)
    logger.info(
        "SYNC PLAN | account=%r | output=%r | qualified=%d | output_items=%d | limited=%d | duplicate_movies=%d | add=%d | remove=%d | item_limit=%s | dry_run=%s | publish_home=%s",
        account_name,
        config.settings.output_collection,
        len(ranked),
        len(desired),
        truncated,
        duplicate_recommendations,
        len(add_ids),
        len(remove_ids),
        maximum if maximum is not None else "unlimited",
        config.settings.dry_run,
        will_publish,
    )

    logger.info("QUALIFYING MOVIES | count=%d | before output limit", len(ranked))
    for index, recommendation in enumerate(ranked, start=1):
        logger.info(
            "  QUALIFIED %03d | franchise=%r | movie=%r | last_watched=%s",
            index,
            recommendation.collection,
            _title(recommendation.movie),
            _timestamp(recommendation) or "unknown",
        )

    logger.info(
        "SELECTED MOVIES | count=%d | limit=%s",
        len(desired),
        maximum if maximum is not None else "unlimited",
    )
    for recommendation in selected:
        item_id = _id(recommendation.movie)
        action = "KEEP" if item_id in current else "ADD"
        logger.info(
            "  %s | franchise=%r | movie=%r | last_watched=%s",
            action,
            recommendation.collection,
            _title(recommendation.movie),
            _timestamp(recommendation) or "unknown",
        )

    logger.info("MEMBERSHIP CHANGES | add=%d | remove=%d", len(add_ids), len(remove_ids))
    if config.settings.dry_run:
        for key in add_ids:
            logger.info("  WOULD ADD | movie=%r | rating_key=%s", _title(desired[key]), key)
        for key in remove_ids:
            logger.info("  WOULD REMOVE | movie=%r | rating_key=%s", _title(current[key]), key)
    if truncated:
        logger.info("OUTPUT LIMIT | omitted=%d qualifying recommendations", truncated)
    if duplicate_recommendations:
        logger.info("DUPLICATE MOVIES | collapsed=%d recommendations for movies already in the output list", duplicate_recommendations)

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
            library_movies = section.search(maxresults=1)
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

    if not _sort_title_matches(getattr(output, "titleSort", None), sort_title, explicit_sort_title):
        output.editSortTitle(sort_title)
        logger.info("SORT TITLE UPDATED | collection=%r | sort_title=%r", config.settings.output_collection, sort_title)

    if desired:
        # PlexAPI caches Collection.items() on the instance. Fetch a new
        # collection after membership edits before comparing or moving items.
        def fresh_output() -> Any:
            matches = [c for c in section.collections() if _id(c) == _id(output)]
            if len(matches) != 1:
                raise SyncSafetyError("Could not reload the output collection")
            return matches[0]

        output = fresh_output()
        if getattr(output, "collectionSort", None) != CUSTOM_COLLECTION_SORT:
            output.sortUpdate(sort="custom")
            output = fresh_output()
        ordered_output_items = output.items()
        output_by_id = {_id(item): item for item in ordered_output_items}
        if set(output_by_id) != set(desired):
            raise SyncSafetyError("Output membership after changes does not match the desired set")
        actual_order = [_id(item) for item in ordered_output_items]
        desired_order = list(desired)
        if actual_order != desired_order:
            previous = None
            for key in desired_order:
                output.moveItem(output_by_id[key], after=previous)
                previous = output_by_id[key]
            actual_order = [_id(item) for item in fresh_output().items()]
            if actual_order != desired_order:
                raise SyncSafetyError("Plex did not apply the requested custom collection order")
            logger.info("ORDER UPDATED | collection=%r | movies=%d", config.settings.output_collection, len(desired_order))

    if config.settings.publish_home:
        visible = [c for c in publish_section.collections() if str(c.title).strip().casefold() == config.settings.output_collection.strip().casefold()] if publish_section is not None else [output]
        if len(visible) != 1:
            raise SyncSafetyError("Output collection is not visible in the account's Plex session")
        managed_hub = visible[0].visibility()
        if not bool(getattr(managed_hub, "promotedToOwnHome", False)):
            managed_hub.promoteHome()
            logger.info("PUBLISHED HOME | collection=%r", config.settings.output_collection)
        published_home = True

    return SyncReport(False, created, adds, removes, recommendation_rows, truncated, published_home)
