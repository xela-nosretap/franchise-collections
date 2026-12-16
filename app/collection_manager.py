from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .config import AppConfig
from .franchise_engine import calculate_recommendations

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SyncReport:
    dry_run: bool
    created: bool
    additions: tuple[str, ...]
    removals: tuple[str, ...]
    recommendations: tuple[str, ...]


class SyncSafetyError(RuntimeError):
    pass


def _id(item: Any) -> str:
    return str(getattr(item, "ratingKey", ""))


def _title(item: Any) -> str:
    return str(getattr(item, "title", _id(item)))


def synchronize(section: Any, scanned: list[tuple[str, list[Any], dict[str, bool], str, list[Any] | None]], config: AppConfig) -> SyncReport:
    recommendations = calculate_recommendations(scanned)
    desired: dict[str, Any] = { _id(result.movie): result.movie for result in recommendations }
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
    change_count = len(add_ids) + len(remove_ids)
    if change_count > config.settings.max_changes:
        raise SyncSafetyError(f"Planned {change_count} changes exceeds max_changes={config.settings.max_changes}; no changes applied")

    adds = tuple(_title(desired[key]) for key in add_ids)
    removes = tuple(_title(current[key]) for key in remove_ids)
    rec_titles = tuple(_title(item) for item in desired.values())
    logger.info("Sync plan output=%r add=%s remove=%s dry_run=%s", config.settings.output_collection, adds, removes, config.settings.dry_run)

    created = False
    if config.settings.dry_run:
        return SyncReport(True, False, adds, removes, rec_titles)

    if output is None:
        output = section.createCollection(config.settings.output_collection, items=[])
        created = True
        logger.info("Created output collection=%r", config.settings.output_collection)
    if add_ids:
        output.addItems([desired[key] for key in add_ids])
        for key in add_ids:
            logger.info("Added movie=%r output=%r", _title(desired[key]), config.settings.output_collection)
    if remove_ids:
        output.removeItems([current[key] for key in remove_ids])
        for key in remove_ids:
            logger.info("Removed movie=%r output=%r", _title(current[key]), config.settings.output_collection)
    return SyncReport(False, created, adds, removes, rec_titles)
