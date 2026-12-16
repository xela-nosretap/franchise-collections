from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence


class OrderingError(ValueError):
    pass


def _key(item: Any) -> str:
    return str(getattr(item, "ratingKey", ""))


def order_movies(items: Sequence[Any], mode: str, custom: list[Any] | None = None) -> list[Any]:
    movies = list(items)
    if mode == "title":
        return sorted(movies, key=lambda item: (str(getattr(item, "title", "")).casefold(), _key(item)))
    if mode == "release_date":
        def release_key(item: Any) -> tuple[str, str, str]:
            value = getattr(item, "originallyAvailableAt", None) or getattr(item, "year", None)
            if isinstance(value, (date, datetime)):
                normalized = value.isoformat()
            elif value:
                normalized = str(value)
            else:
                normalized = "9999"
            return normalized, str(getattr(item, "title", "")).casefold(), _key(item)
        return sorted(movies, key=release_key)
    if mode != "custom":
        raise OrderingError(f"Unsupported ordering mode: {mode}")
    if not custom:
        raise OrderingError("Custom ordering requires a non-empty list")

    by_id = {_key(item): item for item in movies}
    by_title: dict[str, list[Any]] = {}
    for item in movies:
        by_title.setdefault(str(getattr(item, "title", "")).casefold(), []).append(item)

    ordered: list[Any] = []
    used: set[str] = set()
    for entry in custom:
        # Numeric entries and id:... strings refer to stable Plex rating keys.
        entry_text = str(entry)
        if isinstance(entry, int) or entry_text.startswith("id:"):
            identifier = entry_text.removeprefix("id:")
            matches = [by_id[identifier]] if identifier in by_id else []
        else:
            matches = by_title.get(entry_text.casefold(), [])
        if len(matches) != 1:
            reason = "not found" if not matches else "ambiguous"
            raise OrderingError(f"Custom order entry {entry!r} is {reason} in this collection")
        match = matches[0]
        identifier = _key(match)
        if identifier in used:
            raise OrderingError(f"Duplicate item in custom order: {entry!r}")
        used.add(identifier)
        ordered.append(match)
    if len(ordered) != len(movies):
        missing = [f"{getattr(item, 'title', '?')} (ratingKey={_key(item)})" for item in movies if _key(item) not in used]
        raise OrderingError("Custom order does not include every collection movie: " + ", ".join(missing))
    return ordered
